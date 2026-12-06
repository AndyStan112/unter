package win.windogs.unter;

import java.math.*;
import java.util.*;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Component;
import win.windogs.unter.Zones.Position;

/**
 * Fare = (5.00 RON + 2.50 RON per booked road km (straight-line fallback when unavailable)) × the pickup zone's surge multiplier.
 * The rider then pays the fare minus their best discount, if any; the platform takes a commission on the amount due.
 */
@Component
public class Pricing {
    static final BigDecimal BASE=new BigDecimal("5.00"), PER_KM=new BigDecimal("2.50"), NO_SURGE=new BigDecimal("1.00");
    private final JdbcTemplate db;
    public Pricing(JdbcTemplate db) { this.db=db; }

    /** The newest surge rule active in the zone right now, or no surge. */
    public BigDecimal surge(String zone) {
        return db.queryForList("SELECT multiplier FROM surge_rules WHERE zone=? AND starts_at <= now() AND ends_at > now() ORDER BY created_at DESC LIMIT 1",
                BigDecimal.class,zone).stream().findFirst().orElse(NO_SURGE);
    }
    public BigDecimal price(Position pickup, Position dropoff, BigDecimal surge) {
        BigDecimal km=BigDecimal.valueOf(Zones.distanceKm(pickup.lat(),pickup.lon(),dropoff.lat(),dropoff.lon()));
        return price(km.doubleValue()*1000,surge);
    }
    public BigDecimal price(double distanceMeters, BigDecimal surge) {
        return BASE.add(PER_KM.multiply(BigDecimal.valueOf(distanceMeters/1000))).multiply(surge).setScale(2,RoundingMode.HALF_UP);
    }

    static BigDecimal commission(BigDecimal price) {
        return price.multiply(new BigDecimal("0.10")).setScale(2,RoundingMode.HALF_UP);
    }

    /** A discount taken off one fare: which grant, its terms, and the amount in RON. */
    public record AppliedDiscount(UUID id, String kind, Integer tier, BigDecimal percent, BigDecimal maxDiscount, BigDecimal amount) {}

    /** percent of the fare, rounded half up to the bani, at most the grant's cap and never more than the fare. */
    static BigDecimal amount(BigDecimal fare, BigDecimal percent, BigDecimal cap) {
        return fare.multiply(percent).divide(BigDecimal.valueOf(100),2,RoundingMode.HALF_UP).min(cap).min(fare);
    }

    /**
     * The rider's grant giving the largest discount on this fare right now (one discount per trip), or none:
     * active, with uses left. On a tie, the one ending first. A rider has one open trip at a time, so two
     * trips can't take the same last use.
     */
    public Optional<AppliedDiscount> bestDiscount(UUID riderId, BigDecimal fare) {
        return db.query("""
                SELECT id, kind, tier, percent, max_discount FROM rider_discount_uses
                WHERE rider_id=? AND starts_at <= now() AND ends_at > now() AND uses < max_trips
                ORDER BY ends_at, id""",
                (rs,i)->new AppliedDiscount(rs.getObject("id",UUID.class),rs.getString("kind"),rs.getObject("tier",Integer.class),
                        rs.getBigDecimal("percent"),rs.getBigDecimal("max_discount"),
                        amount(fare,rs.getBigDecimal("percent"),rs.getBigDecimal("max_discount"))),riderId)
                .stream().filter(d->d.amount().signum()>0)
                .max(Comparator.comparing(AppliedDiscount::amount));  // max keeps the first of equals: the one ending first
    }
}
