package win.windogs.unter;

import com.fasterxml.jackson.annotation.JsonProperty;
import java.math.BigDecimal;
import java.math.RoundingMode;
import java.sql.*;
import java.time.*;
import java.util.*;
import org.springframework.jdbc.core.RowCallbackHandler;
import org.springframework.jdbc.core.namedparam.MapSqlParameterSource;
import org.springframework.jdbc.core.namedparam.NamedParameterJdbcTemplate;
import org.springframework.transaction.annotation.Transactional;
import org.springframework.web.bind.annotation.*;

/**
 * Read-only aggregates for the client report (docs/rider-discount-plan.md, section 7): rider groups,
 * spend per Bucharest month and what the discounts did. Like Stats, every query runs in a READ ONLY
 * transaction and returns totals only, never a rider's id, name or trips.
 *
 * Group and spend boundaries come from the current discount policy, so they move when it changes.
 * Spend is the fare before discounts of completed trips, by completed_at, as the discount job counts it.
 */
@RestController
@Transactional(readOnly=true)
public class RiderStats {
    static final Duration MAX_WINDOW=Duration.ofDays(93), DEFAULT_WINDOW=Duration.ofDays(7);
    private static final BigDecimal NEAR=new BigDecimal("0.8");  // "near" a tier: within 20 % below its threshold
    private final NamedParameterJdbcTemplate db;
    private final Discounts discounts;
    public RiderStats(NamedParameterJdbcTemplate db, Discounts discounts) { this.db=db; this.discounts=discounts; }

    // ---- GET /stats/riders ----

    /** A partition of all riders by their last completed trip: the groups add up to total. */
    public record Groups(long total, @JsonProperty("new_30d") long new30d, long neverRode, long active, long atRisk,
                         long lapsedWinbackEligible, long lapsedTooFewTrips, long gone) {}
    public record Thresholds(int atRiskDays, int inactiveDays, int maxDays, int minTrips, BigDecimal tier1SpendRon, BigDecimal tier2SpendRon) {}
    /** Riders who completed a trip in the month, by spend. near_tier1 is part of below_tier1, near_tier2 part of tier1. */
    public record MonthSpend(LocalDate month, long rode, long belowTier1, long nearTier1, long tier1, long nearTier2, long tier2,
                             BigDecimal totalSpend, BigDecimal medianSpend) {}
    /** Of last month's Tier 1/2 riders: how many rode this month, and how many already spent enough for the same tier again. */
    public record Retention(long lastMonthTiered, long ridingThisMonth, long requalifiedSoFar) {}
    public record RiderSnapshot(Instant asOf, long policyId, Thresholds thresholds, Groups riders, MonthSpend lastMonth,
                                MonthSpend thisMonth, Retention tierRetention) {}

    @GetMapping("/stats/riders")
    public RiderSnapshot riders() {
        Discounts.Policy policy=discounts.policy();
        Discounts.Month month=discounts.month();
        // At risk: the last 30 % of the inactivity period before win-back (21-30 days with the default 30).
        int atRisk=Math.max(1,(int)Math.floor(policy.winbackInactiveDays()*0.7));
        Thresholds thresholds=new Thresholds(atRisk,policy.winbackInactiveDays(),policy.winbackMaxDays(),policy.winbackMinTrips(),
                policy.tier1SpendRon(),policy.tier2SpendRon());
        MapSqlParameterSource p=new MapSqlParameterSource("now",month.now()).addValue("risk",atRisk)
                .addValue("inactive",policy.winbackInactiveDays()).addValue("max",policy.winbackMaxDays()).addValue("min",policy.winbackMinTrips());
        Groups groups=db.queryForObject("""
                SELECT count(*) AS total,
                  count(*) FILTER (WHERE created_at > CAST(:now AS timestamptz) - interval '30 days') AS new_30d,
                  count(*) FILTER (WHERE last_completed_at IS NULL) AS never_rode,
                  count(*) FILTER (WHERE last_completed_at > CAST(:now AS timestamptz) - make_interval(days => :risk)) AS active,
                  count(*) FILTER (WHERE last_completed_at <= CAST(:now AS timestamptz) - make_interval(days => :risk)
                                     AND last_completed_at > CAST(:now AS timestamptz) - make_interval(days => :inactive)) AS at_risk,
                  count(*) FILTER (WHERE last_completed_at <= CAST(:now AS timestamptz) - make_interval(days => :inactive)
                                     AND last_completed_at >= CAST(:now AS timestamptz) - make_interval(days => :max)
                                     AND completed_trips >= :min) AS eligible,
                  count(*) FILTER (WHERE last_completed_at <= CAST(:now AS timestamptz) - make_interval(days => :inactive)
                                     AND last_completed_at >= CAST(:now AS timestamptz) - make_interval(days => :max)
                                     AND completed_trips < :min) AS too_few,
                  count(*) FILTER (WHERE last_completed_at < CAST(:now AS timestamptz) - make_interval(days => :max)) AS gone
                FROM riders""",p,(rs,i)->new Groups(rs.getLong("total"),rs.getLong("new_30d"),rs.getLong("never_rode"),rs.getLong("active"),
                rs.getLong("at_risk"),rs.getLong("eligible"),rs.getLong("too_few"),rs.getLong("gone")));
        return new RiderSnapshot(month.now().toInstant(),policy.id(),thresholds,groups,
                spend(month.month().minusMonths(1),month.previousStart(),month.start(),policy),
                spend(month.month(),month.start(),month.nextStart(),policy),retention(month,policy));
    }

    private static final String SPEND="""
            SELECT rider_id, sum(coalesce(fare_before_discount, price)) AS spend FROM trips
            WHERE status = 'COMPLETED' AND completed_at >= %s AND completed_at < %s GROUP BY rider_id""";

    private MonthSpend spend(LocalDate label, OffsetDateTime start, OffsetDateTime end, Discounts.Policy policy) {
        BigDecimal t1=policy.tier1SpendRon(), t2=policy.tier2SpendRon();
        MapSqlParameterSource p=new MapSqlParameterSource("start",start).addValue("end",end).addValue("t1",t1).addValue("t2",t2)
                .addValue("near1",t1.multiply(NEAR)).addValue("near2",t1.max(t2.multiply(NEAR)));
        return db.queryForObject("WITH s AS ("+SPEND.formatted(":start",":end")+")"+"""
                SELECT count(*) AS rode,
                  count(*) FILTER (WHERE spend < :t1) AS below_tier1,
                  count(*) FILTER (WHERE spend >= :near1 AND spend < :t1) AS near_tier1,
                  count(*) FILTER (WHERE spend >= :t1 AND spend < :t2) AS tier1,
                  count(*) FILTER (WHERE spend >= :near2 AND spend < :t2) AS near_tier2,
                  count(*) FILTER (WHERE spend >= :t2) AS tier2,
                  coalesce(sum(spend), 0) AS total_spend,
                  round(CAST(percentile_cont(0.5) WITHIN GROUP (ORDER BY spend) AS numeric), 2) AS median_spend
                FROM s""",p,(rs,i)->new MonthSpend(label,rs.getLong("rode"),rs.getLong("below_tier1"),rs.getLong("near_tier1"),
                rs.getLong("tier1"),rs.getLong("near_tier2"),rs.getLong("tier2"),rs.getBigDecimal("total_spend"),rs.getBigDecimal("median_spend")));
    }

    private Retention retention(Discounts.Month month, Discounts.Policy policy) {
        MapSqlParameterSource p=new MapSqlParameterSource("previous",month.previousStart()).addValue("start",month.start())
                .addValue("next",month.nextStart()).addValue("t1",policy.tier1SpendRon()).addValue("t2",policy.tier2SpendRon());
        return db.queryForObject("WITH last AS ("+SPEND.formatted(":previous",":start")+"), cur AS ("+SPEND.formatted(":start",":next")+")"+"""
                SELECT count(*) AS tiered, count(n.rider_id) AS riding,
                  count(*) FILTER (WHERE n.spend >= CASE WHEN l.spend >= :t2 THEN :t2 ELSE :t1 END) AS requalified
                FROM last l LEFT JOIN cur n ON n.rider_id = l.rider_id
                WHERE l.spend >= :t1""",p,(rs,i)->new Retention(rs.getLong("tiered"),rs.getLong("riding"),rs.getLong("requalified")));
    }

    // ---- GET /stats/discounts ----

    public record PolicyState(long id, boolean changedInWindow) {}
    public record Granted(long winback, long loyaltyTier1, long loyaltyTier2) {}
    /** The newest job run's counts per kind; each run counts the riders as they are at that moment. */
    public record LatestRun(Instant ranAt, Discounts.KindRun winback, Discounts.KindRun loyalty) {}
    /** The most riders the budget blocked at once, over the runs in the window. */
    public record Blocked(long winback, long loyalty) {}
    public record KindTrips(long discountedTrips, BigDecimal fareTotal, BigDecimal discountTotal, BigDecimal avgDiscount,
                            Double discountShare, long capHits, Double capHitRate) {}
    public record TripsByKind(KindTrips winback, KindTrips loyalty) {}
    /**
     * Win-back grants that ended in the window. followed_up: used ones that ended at least 30 days ago;
     * rode_again_30d: of those, riders who completed another trip, not on that grant, within 30 days of its end.
     */
    public record Outcome(long ended, long used, long usedFully, long unused, long followedUp,
                          @JsonProperty("rode_again_30d") long rodeAgain30d) {}
    /**
     * A budget month: what its grants reserve now (as the job counts it), the discounts paid on completed trips,
     * and for the current month, spent projected to the month's end (null in its first day).
     */
    public record MonthBudget(LocalDate month, BigDecimal budget, BigDecimal reserved, BigDecimal spent, BigDecimal remaining,
                              BigDecimal projectedSpend) {}
    public record Budgets(MonthBudget thisMonth, MonthBudget lastMonth) {}
    public record DiscountStats(Instant from, Instant to, PolicyState policy, Granted granted, LatestRun latestRun,
                                Blocked maxBlockedByBudget, TripsByKind trips, Outcome winbackOutcome, Budgets budget) {}

    @GetMapping("/stats/discounts")
    public DiscountStats discounts(@RequestParam(required=false) String from, @RequestParam(required=false) String to) {
        Stats.Window w=Stats.window(from,to,DEFAULT_WINDOW,MAX_WINDOW);
        MapSqlParameterSource p=w.params();
        Discounts.Policy policy=discounts.policy();
        Discounts.Month month=discounts.month();
        boolean changed=Boolean.TRUE.equals(db.queryForObject(
                "SELECT EXISTS (SELECT 1 FROM discount_policy WHERE created_at >= :from AND created_at < :to)",p,Boolean.class));
        Granted granted=db.queryForObject("""
                SELECT count(*) FILTER (WHERE kind = 'winback') AS winback,
                  count(*) FILTER (WHERE kind = 'loyalty' AND tier = 1) AS tier1,
                  count(*) FILTER (WHERE kind = 'loyalty' AND tier = 2) AS tier2
                FROM rider_discounts WHERE created_at >= :from AND created_at < :to""",p,
                (rs,i)->new Granted(rs.getLong("winback"),rs.getLong("tier1"),rs.getLong("tier2")));
        Map<String,Discounts.KindRun> latest=new HashMap<>();
        Instant[] ranAt={null};
        db.query("SELECT DISTINCT ON (kind) * FROM discount_runs ORDER BY kind, ran_at DESC",(RowCallbackHandler) rs->{
            Instant at=Rows.time(rs,"ran_at");
            if (ranAt[0]==null || at.isAfter(ranAt[0])) ranAt[0]=at;
            latest.put(rs.getString("kind"),new Discounts.KindRun(rs.getString("kind"),rs.getInt("qualified"),rs.getInt("granted"),
                    rs.getInt("blocked_by_budget"),rs.getInt("skipped_active"),rs.getInt("skipped_cooldown")));
        });
        Blocked blocked=db.queryForObject("""
                SELECT coalesce(max(blocked_by_budget) FILTER (WHERE kind = 'winback'), 0) AS winback,
                  coalesce(max(blocked_by_budget) FILTER (WHERE kind = 'loyalty'), 0) AS loyalty
                FROM discount_runs WHERE ran_at >= :from AND ran_at < :to""",p,(rs,i)->new Blocked(rs.getLong("winback"),rs.getLong("loyalty")));
        Map<String,KindTrips> trips=new HashMap<>();
        db.query("""
                SELECT d.kind, count(*) AS trips, sum(t.fare_before_discount) AS fares, sum(t.discount_amount) AS discounts,
                  round(avg(t.discount_amount), 2) AS avg_discount,
                  round(sum(t.discount_amount) / NULLIF(sum(t.fare_before_discount), 0), 3) AS share,
                  count(*) FILTER (WHERE round(t.fare_before_discount * d.percent / 100, 2) > d.max_discount) AS cap_hits
                FROM trips t JOIN rider_discounts d ON d.id = t.discount_id
                WHERE t.status = 'COMPLETED' AND t.completed_at >= :from AND t.completed_at < :to GROUP BY d.kind""",p,(RowCallbackHandler) rs->{
            long count=rs.getLong("trips"), caps=rs.getLong("cap_hits");
            trips.put(rs.getString("kind"),new KindTrips(count,rs.getBigDecimal("fares"),rs.getBigDecimal("discounts"),rs.getBigDecimal("avg_discount"),
                    number(rs,"share"),caps,Math.round(1000.0*caps/count)/1000.0));
        });
        KindTrips none=new KindTrips(0,BigDecimal.ZERO,BigDecimal.ZERO,null,null,0,null);
        Outcome outcome=db.queryForObject("""
                SELECT count(*) AS ended, count(*) FILTER (WHERE uses > 0) AS used, count(*) FILTER (WHERE uses >= max_trips) AS used_fully,
                  count(*) FILTER (WHERE uses = 0) AS unused,
                  count(*) FILTER (WHERE uses > 0 AND ends_at <= now() - interval '30 days') AS followed_up,
                  count(*) FILTER (WHERE uses > 0 AND ends_at <= now() - interval '30 days' AND EXISTS (
                    SELECT 1 FROM trips t WHERE t.rider_id = g.rider_id AND t.status = 'COMPLETED' AND t.completed_at > g.ends_at
                      AND t.completed_at <= g.ends_at + interval '30 days' AND t.discount_id IS DISTINCT FROM g.id)) AS rode_again
                FROM rider_discount_uses g
                WHERE kind = 'winback' AND ends_at >= :from AND ends_at < :to AND ends_at <= now()""",p,
                (rs,i)->new Outcome(rs.getLong("ended"),rs.getLong("used"),rs.getLong("used_fully"),rs.getLong("unused"),
                        rs.getLong("followed_up"),rs.getLong("rode_again")));
        Budgets budgets=new Budgets(budget(month.month(),month.start(),month.nextStart(),month.now(),true),
                budget(month.month().minusMonths(1),month.previousStart(),month.start(),month.now(),false));
        return new DiscountStats(w.from().toInstant(),w.to().toInstant(),new PolicyState(policy.id(),changed),granted,
                ranAt[0]==null ? null : new LatestRun(ranAt[0],latest.get("winback"),latest.get("loyalty")),blocked,
                new TripsByKind(trips.getOrDefault("winback",none),trips.getOrDefault("loyalty",none)),outcome,budgets);
    }

    /** The budget is the policy's in force at the month's end, or the oldest one for a month before any policy. */
    private MonthBudget budget(LocalDate budgetMonth, OffsetDateTime start, OffsetDateTime end, OffsetDateTime now, boolean current) {
        MapSqlParameterSource p=new MapSqlParameterSource("month",budgetMonth).addValue("end",end).addValue("now",now);
        return db.queryForObject("""
                SELECT coalesce((SELECT monthly_budget_ron FROM discount_policy WHERE created_at < :end ORDER BY id DESC LIMIT 1),
                                (SELECT monthly_budget_ron FROM discount_policy ORDER BY id LIMIT 1)) AS budget,
                  (SELECT coalesce(sum(used + CASE WHEN ends_at > :now THEN greatest(max_trips - uses, 0) * max_discount ELSE 0 END), 0)
                   FROM rider_discount_uses WHERE budget_month = :month) AS reserved,
                  (SELECT coalesce(sum(t.discount_amount), 0) FROM trips t JOIN rider_discounts d ON d.id = t.discount_id
                   WHERE d.budget_month = :month AND t.status = 'COMPLETED') AS spent""",p,(rs,i)->{
            BigDecimal budget=rs.getBigDecimal("budget"), reserved=rs.getBigDecimal("reserved"), spent=rs.getBigDecimal("spent");
            BigDecimal projected=null;
            Duration elapsed=Duration.between(start,now);
            if (current && elapsed.compareTo(Duration.ofDays(1))>=0)
                projected=spent.multiply(BigDecimal.valueOf(Duration.between(start,end).toSeconds()))
                        .divide(BigDecimal.valueOf(elapsed.toSeconds()),2,RoundingMode.HALF_UP);
            return new MonthBudget(budgetMonth,budget,reserved,spent,budget.subtract(reserved),projected);
        });
    }

    private static Double number(ResultSet rs, String column) throws SQLException {
        BigDecimal value=rs.getBigDecimal(column);
        return value==null ? null : value.doubleValue();
    }
}
