package win.windogs.unter;

import jakarta.validation.Valid;
import jakarta.validation.constraints.NotNull;
import java.math.BigDecimal;
import java.sql.*;
import java.time.*;
import java.util.*;
import java.util.concurrent.TimeUnit;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.core.RowCallbackHandler;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.transaction.PlatformTransactionManager;
import org.springframework.transaction.annotation.Transactional;
import org.springframework.transaction.support.TransactionTemplate;
import org.springframework.web.bind.annotation.*;
import com.fasterxml.jackson.core.JsonProcessingException;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;

/**
 * Automatic rider discounts (docs/rider-discount-plan.md, section 4): win-back for riders who stopped
 * riding, loyalty for riders who spent a lot last month. Nobody approves single grants: admins set the
 * policy, and this job applies it. The platform pays every discount, so a grant is only made when this
 * month's budget can cover the most it could ever cost.
 */
@RestController
public class Discounts {
    private static final Logger log=LoggerFactory.getLogger(Discounts.class);
    static final String ZONE="Europe/Bucharest";
    private static final long LOCK=0x756e746572_02L;  // pg advisory lock: one job run at a time, on any instance
    private final JdbcTemplate db;
    private final TransactionTemplate tx;
    private final Outbox outbox;
    private final ObjectMapper json;
    public Discounts(JdbcTemplate db, PlatformTransactionManager transactions, Outbox outbox, ObjectMapper json) {
        this.db=db; this.tx=new TransactionTemplate(transactions); this.outbox=outbox; this.json=json;
    }

    public record Policy(long id, boolean enabled, BigDecimal monthlyBudgetRon,
                         int winbackInactiveDays, int winbackMaxDays, int winbackMinTrips, BigDecimal winbackPercent,
                         BigDecimal winbackMaxRon, int winbackTrips, int winbackValidDays, int winbackCooldownDays,
                         BigDecimal tier1SpendRon, BigDecimal tier1Percent, BigDecimal tier1MaxRon,
                         BigDecimal tier2SpendRon, BigDecimal tier2Percent, BigDecimal tier2MaxRon,
                         int loyaltyTrips, Instant createdAt) {}
    public record NewPolicy(@NotNull Boolean enabled, @NotNull BigDecimal monthlyBudgetRon,
                            @NotNull Integer winbackInactiveDays, @NotNull Integer winbackMaxDays, @NotNull Integer winbackMinTrips,
                            @NotNull BigDecimal winbackPercent, @NotNull BigDecimal winbackMaxRon, @NotNull Integer winbackTrips,
                            @NotNull Integer winbackValidDays, @NotNull Integer winbackCooldownDays,
                            @NotNull BigDecimal tier1SpendRon, @NotNull BigDecimal tier1Percent, @NotNull BigDecimal tier1MaxRon,
                            @NotNull BigDecimal tier2SpendRon, @NotNull BigDecimal tier2Percent, @NotNull BigDecimal tier2MaxRon,
                            @NotNull Integer loyaltyTrips) {}
    public record PolicyEvent(Policy policy) {}
    public record Discount(UUID id, UUID riderId, String kind, Integer tier, BigDecimal percent, BigDecimal maxDiscount,
                           int maxTrips, Instant startsAt, Instant endsAt, LocalDate budgetMonth, LocalDate period,
                           long policyId, JsonNode basis, Instant createdAt) {}
    public record DiscountEvent(Discount discount) {}
    public record KindRun(String kind, int qualified, int granted, int blockedByBudget, int skippedActive, int skippedCooldown) {}
    public record Budget(LocalDate month, BigDecimal budget, BigDecimal reserved, BigDecimal remaining) {}
    public record Run(Instant ranAt, long policyId, boolean enabled, Budget budget, List<KindRun> runs) {}
    /** The Bucharest month the job is working in, as the database sees it. */
    record Month(OffsetDateTime now, LocalDate month, OffsetDateTime start, OffsetDateTime previousStart, OffsetDateTime nextStart) {}

    // ---- Policy ----

    Policy mapPolicy(ResultSet rs, int row) throws SQLException {
        return new Policy(rs.getLong("id"),rs.getBoolean("enabled"),rs.getBigDecimal("monthly_budget_ron"),
                rs.getInt("winback_inactive_days"),rs.getInt("winback_max_days"),rs.getInt("winback_min_trips"),rs.getBigDecimal("winback_percent"),
                rs.getBigDecimal("winback_max_ron"),rs.getInt("winback_trips"),rs.getInt("winback_valid_days"),rs.getInt("winback_cooldown_days"),
                rs.getBigDecimal("tier1_spend_ron"),rs.getBigDecimal("tier1_percent"),rs.getBigDecimal("tier1_max_ron"),
                rs.getBigDecimal("tier2_spend_ron"),rs.getBigDecimal("tier2_percent"),rs.getBigDecimal("tier2_max_ron"),
                rs.getInt("loyalty_trips"),Rows.time(rs,"created_at"));
    }
    @GetMapping("/discount-policy") public Policy policy() {
        return db.query("SELECT * FROM discount_policy ORDER BY id DESC LIMIT 1",this::mapPolicy).get(0);
    }
    /** Saves a new version; grants already made keep the terms of the version that made them. */
    @PutMapping("/discount-policy") @Transactional
    public Policy savePolicy(@Valid @RequestBody NewPolicy p) {
        money(p.monthlyBudgetRon(),"monthly_budget_ron",BigDecimal.ZERO,true,new BigDecimal("1000000"));
        range(p.winbackInactiveDays(),"winback_inactive_days",1,365);
        range(p.winbackMaxDays(),"winback_max_days",p.winbackInactiveDays()+1,730);
        range(p.winbackMinTrips(),"winback_min_trips",1,1000);
        percent(p.winbackPercent(),"winback_percent");
        money(p.winbackMaxRon(),"winback_max_ron",BigDecimal.ZERO,false,new BigDecimal("100"));
        range(p.winbackTrips(),"winback_trips",1,100);
        range(p.winbackValidDays(),"winback_valid_days",1,90);
        range(p.winbackCooldownDays(),"winback_cooldown_days",0,730);
        money(p.tier1SpendRon(),"tier1_spend_ron",BigDecimal.ZERO,false,new BigDecimal("1000000"));
        percent(p.tier1Percent(),"tier1_percent");
        money(p.tier1MaxRon(),"tier1_max_ron",BigDecimal.ZERO,false,new BigDecimal("100"));
        money(p.tier2SpendRon(),"tier2_spend_ron",p.tier1SpendRon(),false,new BigDecimal("1000000"));
        percent(p.tier2Percent(),"tier2_percent");
        money(p.tier2MaxRon(),"tier2_max_ron",BigDecimal.ZERO,false,new BigDecimal("100"));
        range(p.loyaltyTrips(),"loyalty_trips",1,100);
        Policy saved=db.query("""
                INSERT INTO discount_policy(enabled,monthly_budget_ron,winback_inactive_days,winback_max_days,winback_min_trips,
                  winback_percent,winback_max_ron,winback_trips,winback_valid_days,winback_cooldown_days,tier1_spend_ron,tier1_percent,
                  tier1_max_ron,tier2_spend_ron,tier2_percent,tier2_max_ron,loyalty_trips)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) RETURNING *""",this::mapPolicy,
                p.enabled(),p.monthlyBudgetRon(),p.winbackInactiveDays(),p.winbackMaxDays(),p.winbackMinTrips(),p.winbackPercent(),
                p.winbackMaxRon(),p.winbackTrips(),p.winbackValidDays(),p.winbackCooldownDays(),p.tier1SpendRon(),p.tier1Percent(),
                p.tier1MaxRon(),p.tier2SpendRon(),p.tier2Percent(),p.tier2MaxRon(),p.loyaltyTrips()).get(0);
        outbox.add("discount.policy_changed",new PolicyEvent(saved));
        return saved;
    }
    private static void range(int value, String field, int min, int max) {
        if (value<min || value>max) throw Errors.badRequest("invalid_request",field+" must be between "+min+" and "+max);
    }
    private static void percent(BigDecimal value, String field) {
        money(value,field,BigDecimal.ZERO,false,new BigDecimal("50"));
    }
    /** At most 2 decimals, above `min` (or equal to it when allowed), at most `max`. */
    private static void money(BigDecimal value, String field, BigDecimal min, boolean minAllowed, BigDecimal max) {
        int above=value.compareTo(min);
        if (value.stripTrailingZeros().scale()>2 || above<0 || (above==0 && !minAllowed) || value.compareTo(max)>0)
            throw Errors.badRequest("invalid_request",field+" must be "+(minAllowed ? "at least " : "above ")+min.toPlainString()
                    +" and at most "+max.toPlainString()+", with at most 2 decimals");
    }

    // ---- Grants ----

    Discount mapDiscount(ResultSet rs, int row) throws SQLException {
        Integer tier=rs.getObject("tier",Integer.class);  // null for win-back
        try {
            return new Discount(rs.getObject("id",UUID.class),rs.getObject("rider_id",UUID.class),rs.getString("kind"),
                    tier,rs.getBigDecimal("percent"),rs.getBigDecimal("max_discount"),rs.getInt("max_trips"),
                    Rows.time(rs,"starts_at"),Rows.time(rs,"ends_at"),rs.getObject("budget_month",LocalDate.class),
                    rs.getObject("period",LocalDate.class),rs.getLong("policy_id"),json.readTree(rs.getString("basis")),Rows.time(rs,"created_at"));
        } catch (JsonProcessingException e) { throw new IllegalStateException("Stored basis is not JSON",e); }
    }

    /** A grant the rider can use now, with the uses it has left. */
    public record RiderDiscount(UUID id, String kind, Integer tier, BigDecimal percent, BigDecimal maxDiscount, int maxTrips,
                                int tripsLeft, Instant startsAt, Instant endsAt) {}

    /** The rider's usable discounts, ending soonest first. A trip uses only the largest one for its fare. */
    @GetMapping("/riders/{id}/discounts")
    public List<RiderDiscount> riderDiscounts(@PathVariable UUID id) {
        if (db.queryForObject("SELECT count(*) FROM riders WHERE id=?",Integer.class,id)==0) throw Errors.notFound("Rider");
        return db.query("""
                SELECT * FROM rider_discount_uses
                WHERE rider_id=? AND starts_at <= now() AND ends_at > now() AND uses < max_trips ORDER BY ends_at, id""",
                (rs,i)->new RiderDiscount(rs.getObject("id",UUID.class),rs.getString("kind"),rs.getObject("tier",Integer.class),
                        rs.getBigDecimal("percent"),rs.getBigDecimal("max_discount"),rs.getInt("max_trips"),
                        rs.getInt("max_trips")-rs.getInt("uses"),Rows.time(rs,"starts_at"),Rows.time(rs,"ends_at")),id);
    }

    // ---- The job ----

    @Scheduled(fixedDelayString="${unter.discount-interval-seconds:600}",initialDelayString="${unter.discount-initial-delay-seconds:30}",timeUnit=TimeUnit.SECONDS)
    public void scheduled() {
        try { run(); }
        catch (RuntimeException e) { log.warn("Discount run failed, will retry: {}",e.getClass().getSimpleName()); }
    }
    /** Runs the job now (SERVICE login only, like every write): for admins and for discount-check.py. */
    @PostMapping("/discounts/run") public Run runNow() { return run(); }

    Run run() {
        return tx.execute(status->{
            db.query("SELECT pg_advisory_xact_lock(?)",(RowCallbackHandler) rs->{},LOCK);
            Policy policy=policy();
            Month month=month();
            BigDecimal[] remaining={policy.monthlyBudgetRon().subtract(reserved(month))};
            if (!policy.enabled())
                return new Run(month.now().toInstant(),policy.id(),false,budget(policy,month,remaining[0]),List.of());
            List<KindRun> runs=List.of(loyalty(policy,month,remaining),winback(policy,month,remaining));
            for (KindRun run:runs)
                db.update("INSERT INTO discount_runs(id,ran_at,policy_id,kind,qualified,granted,blocked_by_budget,skipped_active,skipped_cooldown) VALUES (?,?,?,?,?,?,?,?,?)",
                        UUID.randomUUID(),month.now(),policy.id(),run.kind(),run.qualified(),run.granted(),run.blockedByBudget(),run.skippedActive(),run.skippedCooldown());
            db.update("DELETE FROM discount_runs WHERE ran_at < now() - interval '180 days'");
            return new Run(month.now().toInstant(),policy.id(),true,budget(policy,month,remaining[0]),runs);
        });
    }
    /** The current Bucharest month and its neighbours, by the database clock (also used by RiderStats). */
    Month month() {
        return db.queryForObject("""
                SELECT now() AS now, date_trunc('month', now() AT TIME ZONE ?)::date AS month,
                  date_trunc('month', now() AT TIME ZONE ?) AT TIME ZONE ? AS start,
                  (date_trunc('month', now() AT TIME ZONE ?) - interval '1 month') AT TIME ZONE ? AS previous_start,
                  (date_trunc('month', now() AT TIME ZONE ?) + interval '1 month') AT TIME ZONE ? AS next_start""",
                (rs,i)->new Month(rs.getObject("now",OffsetDateTime.class),rs.getObject("month",LocalDate.class),
                        rs.getObject("start",OffsetDateTime.class),rs.getObject("previous_start",OffsetDateTime.class),
                        rs.getObject("next_start",OffsetDateTime.class)),ZONE,ZONE,ZONE,ZONE,ZONE,ZONE,ZONE);
    }
    private static Budget budget(Policy policy, Month month, BigDecimal remaining) {
        return new Budget(month.month(),policy.monthlyBudgetRon(),policy.monthlyBudgetRon().subtract(remaining),remaining);
    }
    /**
     * What this month's grants can still cost at most: discounts already used, plus every remaining use
     * at its cap while the grant is active. An ended grant keeps only what was used.
     */
    private BigDecimal reserved(Month month) {
        return db.queryForObject("""
                SELECT coalesce(sum(used + CASE WHEN ends_at > ? THEN greatest(max_trips - uses, 0) * max_discount ELSE 0 END), 0)
                FROM rider_discount_uses WHERE budget_month = ?""",BigDecimal.class,month.now(),month.month());
    }

    /** Last month's spend before discounts sets this month's tier. Tier 2 first, then higher spend. */
    private KindRun loyalty(Policy policy, Month month, BigDecimal[] remaining) {
        int qualified=0, granted=0, blocked=0, active=0;
        List<Map<String,Object>> riders=db.queryForList("""
                SELECT s.rider_id, s.spend, (s.spend >= ?) AS tier2,
                  EXISTS (SELECT 1 FROM rider_discounts d WHERE d.rider_id = s.rider_id AND d.kind = 'loyalty' AND d.period = ?) AS granted
                FROM (SELECT rider_id, sum(coalesce(fare_before_discount, price)) AS spend FROM trips
                      WHERE status = 'COMPLETED' AND completed_at >= ? AND completed_at < ? GROUP BY rider_id) s
                WHERE s.spend >= ?
                ORDER BY (s.spend >= ?) DESC, s.spend DESC, s.rider_id""",
                policy.tier2SpendRon(),month.month(),month.previousStart(),month.start(),policy.tier1SpendRon(),policy.tier2SpendRon());
        for (Map<String,Object> rider:riders) {
            qualified++;
            if ((Boolean)rider.get("granted")) { active++; continue; }
            boolean tier2=(Boolean)rider.get("tier2");
            BigDecimal cap=tier2 ? policy.tier2MaxRon() : policy.tier1MaxRon();
            if (!fits(remaining,cap,policy.loyaltyTrips())) { blocked++; continue; }
            Map<String,Object> basis=Map.of("month",month.month().minusMonths(1).toString(),"spend",rider.get("spend"));
            if (grant((UUID)rider.get("rider_id"),"loyalty",tier2 ? 2 : 1,tier2 ? policy.tier2Percent() : policy.tier1Percent(),cap,
                    policy.loyaltyTrips(),month.now(),month.nextStart(),month,month.month(),policy,basis,remaining)) granted++;
            else active++;  // already granted for this month (the advisory lock makes this unlikely)
        }
        return new KindRun("loyalty",qualified,granted,blocked,active,0);
    }

    /** Riders who rode enough before and stopped: not while another grant is usable, once per cooldown. */
    private KindRun winback(Policy policy, Month month, BigDecimal[] remaining) {
        int qualified=0, granted=0, blocked=0, active=0, cooling=0;
        List<Map<String,Object>> riders=db.queryForList("""
                SELECT r.id, r.last_completed_at, r.completed_trips,
                  EXISTS (SELECT 1 FROM rider_discount_uses d WHERE d.rider_id = r.id AND d.starts_at <= ? AND d.ends_at > ?
                          AND d.uses < d.max_trips) AS active,
                  EXISTS (SELECT 1 FROM rider_discounts d WHERE d.rider_id = r.id AND d.kind = 'winback'
                          AND d.created_at > ? - make_interval(days => ?)) AS cooling
                FROM riders r
                WHERE r.completed_trips >= ? AND r.last_completed_at <= ? - make_interval(days => ?)
                  AND r.last_completed_at >= ? - make_interval(days => ?)
                ORDER BY r.last_completed_at DESC, r.id""",
                month.now(),month.now(),month.now(),policy.winbackCooldownDays(),policy.winbackMinTrips(),
                month.now(),policy.winbackInactiveDays(),month.now(),policy.winbackMaxDays());
        for (Map<String,Object> rider:riders) {
            qualified++;
            if ((Boolean)rider.get("active")) { active++; continue; }
            if ((Boolean)rider.get("cooling")) { cooling++; continue; }
            if (!fits(remaining,policy.winbackMaxRon(),policy.winbackTrips())) { blocked++; continue; }
            Object last=rider.get("last_completed_at");
            Map<String,Object> basis=Map.of("last_completed_at",(last instanceof Timestamp t ? t.toInstant() : last).toString(),
                    "completed_trips",rider.get("completed_trips"));
            if (grant((UUID)rider.get("id"),"winback",null,policy.winbackPercent(),policy.winbackMaxRon(),policy.winbackTrips(),
                    month.now(),month.now().plusDays(policy.winbackValidDays()),month,null,policy,basis,remaining)) granted++;
            else active++;
        }
        return new KindRun("winback",qualified,granted,blocked,active,cooling);
    }

    /** Whether the grant's worst case (every use at its cap) fits the budget left this month. */
    private static boolean fits(BigDecimal[] remaining, BigDecimal cap, int trips) {
        return cap.multiply(BigDecimal.valueOf(trips)).compareTo(remaining[0])<=0;
    }
    /** Inserts the grant and its event, and takes its worst case from the budget. False if it already existed. */
    private boolean grant(UUID rider, String kind, Integer tier, BigDecimal percent, BigDecimal cap, int trips, OffsetDateTime starts,
                          OffsetDateTime ends, Month month, LocalDate period, Policy policy, Map<String,Object> basis, BigDecimal[] remaining) {
        String basisJson;
        try { basisJson=json.writeValueAsString(basis); }
        catch (JsonProcessingException e) { throw new IllegalStateException("Basis is not serializable",e); }
        List<Discount> made=db.query("""
                INSERT INTO rider_discounts(id,rider_id,kind,tier,percent,max_discount,max_trips,starts_at,ends_at,budget_month,period,policy_id,basis)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?::jsonb) ON CONFLICT DO NOTHING RETURNING *""",this::mapDiscount,
                UUID.randomUUID(),rider,kind,tier,percent,cap,trips,starts,ends,month.month(),period,policy.id(),basisJson);
        if (made.isEmpty()) return false;
        remaining[0]=remaining[0].subtract(cap.multiply(BigDecimal.valueOf(trips)));
        outbox.add("rider.discount_granted",new DiscountEvent(made.get(0)));
        return true;
    }
}
