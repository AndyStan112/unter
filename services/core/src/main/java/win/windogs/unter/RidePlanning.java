package win.windogs.unter;

import jakarta.validation.Valid;
import jakarta.validation.constraints.NotNull;
import java.math.BigDecimal;
import java.util.UUID;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.web.bind.annotation.*;
import win.windogs.unter.Zones.*;

@RestController
public class RidePlanning {
    private final Routing routing;
    private final Pricing pricing;
    private final Zones zones;
    private final JdbcTemplate db;
    public RidePlanning(Routing routing, Pricing pricing, Zones zones, JdbcTemplate db) { this.routing=routing; this.pricing=pricing; this.zones=zones; this.db=db; }
    /** riderId is optional: with it, the estimate includes the rider's best discount. */
    public record Journey(@NotNull @Valid Point pickup, @NotNull @Valid Point dropoff, UUID riderId) {}
    /**
     * fare is what the rider would pay. It is a preview: the price is fixed when a driver accepts, and a
     * discount that ends or runs out before then doesn't apply.
     */
    public record Estimate(Routing.Route route, BigDecimal fare, BigDecimal fareBeforeDiscount, BigDecimal discountAmount,
                           Pricing.AppliedDiscount discount, BigDecimal surgeMultiplier, String currency, String paymentMode) {}
    @PostMapping("/ride-plan")
    public Estimate plan(@Valid @RequestBody Journey journey) {
        var start=new Position(journey.pickup().lat(),journey.pickup().lon());
        var end=new Position(journey.dropoff().lat(),journey.dropoff().lon());
        var route=routing.route(start,end);
        if (journey.riderId()!=null && db.queryForObject("SELECT count(*) FROM riders WHERE id=?",Integer.class,journey.riderId())==0)
            throw Errors.badRequest("unknown_rider","Unknown rider");
        BigDecimal surge=pricing.surge(zones.nearest(start.lat(),start.lon()));
        BigDecimal fare=pricing.price(route.distanceMeters(),surge);
        Pricing.AppliedDiscount discount=journey.riderId()==null ? null : pricing.bestDiscount(journey.riderId(),fare).orElse(null);
        BigDecimal off=discount==null ? BigDecimal.ZERO : discount.amount();
        return new Estimate(route,fare.subtract(off),fare,off,discount,surge,"RON","mock");
    }
}
