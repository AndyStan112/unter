package win.windogs.unter;

import jakarta.validation.Valid;
import jakarta.validation.constraints.NotNull;
import jakarta.validation.constraints.Size;
import java.math.BigDecimal;
import java.sql.*;
import java.time.Instant;
import java.util.*;
import org.springframework.dao.DuplicateKeyException;
import org.springframework.http.HttpStatus;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.transaction.PlatformTransactionManager;
import org.springframework.transaction.annotation.Transactional;
import org.springframework.transaction.support.TransactionTemplate;
import org.springframework.web.bind.annotation.*;
import win.windogs.unter.Zones.*;

@RestController
public class Trips {
    static final Set<String> STATUSES=Set.of("AWAITING_PAYMENT","REQUESTED","OFFERED","ASSIGNED","PICKED_UP","COMPLETED","CANCELLED","UNMATCHED");
    private final JdbcTemplate db;
    private final TransactionTemplate tx;
    private final Outbox outbox;
    private final Dispatch dispatch;
    private final Zones zones;
    private final Earnings earnings;
    private final Routing routing;
    private final Pricing pricing;
    public Trips(JdbcTemplate db, PlatformTransactionManager transactions, Outbox outbox, Dispatch dispatch, Zones zones, Earnings earnings, Routing routing, Pricing pricing) {
        this.db=db; this.tx=new TransactionTemplate(transactions); this.outbox=outbox; this.dispatch=dispatch; this.zones=zones; this.earnings=earnings; this.routing=routing; this.pricing=pricing;
    }

    public record Trip(UUID id, UUID riderId, UUID driverId, String zone, Position pickup, Position dropoff, String status,
                       BigDecimal surgeMultiplier, BigDecimal price, BigDecimal driverFare, BigDecimal commission, boolean paid, boolean paymentRequired, String refundStatus, Instant refundRequestedAt, Instant refundedAt, String refundedBy, BigDecimal fareBeforeDiscount, BigDecimal discountAmount, UUID discountId, BigDecimal driverBonus, UUID incentiveId, Double distanceMeters, Double durationSeconds, String distanceSource, String pickupLabel, String dropoffLabel, Instant requestedAt, Instant assignedAt,
                       Instant pickedUpAt, Instant completedAt, Instant cancelledAt) {}
    public record TripEvent(Trip trip) {}
    public record NewTrip(@NotNull UUID riderId, @NotNull @Valid Point pickup, @NotNull @Valid Point dropoff, @Size(max=250) String pickupLabel, @Size(max=250) String dropoffLabel) {}
    public record ByRider(@NotNull UUID riderId) {}
    public record ByDriver(@NotNull UUID driverId) {}

    static Trip map(ResultSet rs, int row) throws SQLException {
        return new Trip(rs.getObject("id",UUID.class),rs.getObject("rider_id",UUID.class),rs.getObject("driver_id",UUID.class),rs.getString("zone"),
                new Position(rs.getDouble("pickup_lat"),rs.getDouble("pickup_lon")),new Position(rs.getDouble("dropoff_lat"),rs.getDouble("dropoff_lon")),
                rs.getString("status"),rs.getBigDecimal("surge_multiplier"),rs.getBigDecimal("price"),rs.getBigDecimal("driver_fare"),rs.getBigDecimal("commission"),rs.getBoolean("paid"),rs.getBoolean("payment_required"),rs.getString("refund_status"),Rows.time(rs,"refund_requested_at"),Rows.time(rs,"refunded_at"),rs.getString("refunded_by"),rs.getBigDecimal("fare_before_discount"),rs.getBigDecimal("discount_amount"),rs.getObject("discount_id",UUID.class),rs.getBigDecimal("driver_bonus"),rs.getObject("incentive_id",UUID.class),Rows.decimalDouble(rs,"distance_meters"),Rows.decimalDouble(rs,"duration_seconds"),rs.getString("distance_source"),rs.getString("pickup_label"),rs.getString("dropoff_label"),Rows.time(rs,"requested_at"),
                Rows.time(rs,"assigned_at"),Rows.time(rs,"picked_up_at"),Rows.time(rs,"completed_at"),Rows.time(rs,"cancelled_at"));
    }
    static Trip load(JdbcTemplate db, UUID id) {
        return db.query("SELECT * FROM trips WHERE id=?",Trips::map,id).stream().findFirst().orElseThrow(()->Errors.notFound("Trip"));
    }
    /** Locks the trip row: every change to a trip, its offers and its driver starts here (see Dispatch). */
    private Trip lock(UUID id) {
        return db.query("SELECT * FROM trips WHERE id=? FOR UPDATE",Trips::map,id).stream().findFirst().orElseThrow(()->Errors.notFound("Trip"));
    }
    private Trip update(String sql, Object... args) { return db.query(sql,Trips::map,args).get(0); }

    @PostMapping("/trips") @ResponseStatus(HttpStatus.CREATED)
    public Trip create(@Valid @RequestBody NewTrip trip,
                       @RequestHeader(value="X-Unter-Require-Payment", required=false) String requirePaymentHeader) {
        UUID id=UUID.randomUUID();
        Routing.Route route=routing.route(new Position(trip.pickup().lat(),trip.pickup().lon()),new Position(trip.dropoff().lat(),trip.dropoff().lon()));
        boolean requirePayment="true".equalsIgnoreCase(requirePaymentHeader);
        String zone=zones.nearest(trip.pickup().lat(),trip.pickup().lon());
        boolean dispatchNow=Boolean.TRUE.equals(tx.execute(status->{
            if (db.queryForObject("SELECT count(*) FROM riders WHERE id=?",Integer.class,trip.riderId())==0)
                throw Errors.badRequest("unknown_rider","Unknown rider");
            BigDecimal surge=pricing.surge(zone);
            BigDecimal fare=pricing.price(route.distanceMeters(),surge);
            Optional<Pricing.AppliedDiscount> discount=pricing.bestDiscount(trip.riderId(),fare);
            BigDecimal off=discount.map(Pricing.AppliedDiscount::amount).orElse(BigDecimal.ZERO);
            BigDecimal price=fare.subtract(off), commission=Pricing.commission(price);
            boolean needsPayment=requirePayment && price.signum()>0;
            String initialStatus=needsPayment ? "AWAITING_PAYMENT" : "REQUESTED";
            boolean initialPaid=!needsPayment && price.signum()==0;
            try {
                db.update("""
                        INSERT INTO trips(id,rider_id,zone,pickup_lat,pickup_lon,dropoff_lat,dropoff_lon,status,
                          surge_multiplier,fare_before_discount,discount_amount,discount_id,price,driver_fare,commission,
                          paid,payment_required,distance_meters,duration_seconds,distance_source,pickup_label,dropoff_label)
                        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                        id,trip.riderId(),zone,
                        trip.pickup().lat(),trip.pickup().lon(),trip.dropoff().lat(),trip.dropoff().lon(),initialStatus,
                        surge,fare,off,discount.map(Pricing.AppliedDiscount::id).orElse(null),price,price.subtract(commission),commission,
                        initialPaid,requirePayment,route.distanceMeters(),route.durationSeconds(),route.source(),trip.pickupLabel(),trip.dropoffLabel());
            } catch (DuplicateKeyException e) { throw Errors.conflict("rider_has_open_trip","Rider already has an open trip"); }
            if (!needsPayment) outbox.add("trip.requested",new TripEvent(load(db,id)));
            return !needsPayment;
        }));
        // Look for a driver straight away once the ride is ready; if nobody is free, the background sweep keeps trying.
        if (dispatchNow) dispatch.tryMatch(id);
        return load(db,id);
    }
    @GetMapping("/trips/{id}") public Trip get(@PathVariable UUID id) { return load(db,id); }
    @GetMapping("/trips") public List<Trip> list(@RequestParam(required=false) String status, @RequestParam(required=false) String zone,
                                                 @RequestParam(defaultValue="50") int limit, @RequestParam(required=false) UUID riderId, @RequestParam(required=false) UUID driverId) {
        if (status!=null && !STATUSES.contains(status)) throw Errors.badRequest("invalid_request","Unknown trip status");
        if (limit<1 || limit>200) throw Errors.badRequest("invalid_request","limit must be between 1 and 200");
        return db.query("SELECT * FROM trips WHERE (?::text IS NULL OR status=?) AND (?::text IS NULL OR zone=?) AND (?::uuid IS NULL OR rider_id=?) AND (?::uuid IS NULL OR driver_id=?) ORDER BY requested_at DESC LIMIT ?",
                Trips::map,status,status,zone,zone,riderId,riderId,driverId,driverId,limit);
    }

    @PostMapping("/trips/{id}/cancel") @Transactional
    public Trip cancel(@PathVariable UUID id, @Valid @RequestBody ByRider by) {
        Trip trip=lock(id);
        if (!trip.riderId().equals(by.riderId())) throw Errors.conflict("not_your_trip","Trip belongs to another rider");
        if (!Set.of("AWAITING_PAYMENT","REQUESTED","OFFERED","ASSIGNED").contains(trip.status())) throw Errors.conflict("trip_not_cancellable","Trip is "+trip.status());
        Trip cancelled=update("""
                UPDATE trips
                SET status='CANCELLED',
                    cancelled_at=now(),
                    refund_status=CASE WHEN paid AND refund_status IS NULL THEN 'PENDING' ELSE refund_status END,
                    refund_requested_at=CASE WHEN paid AND refund_status IS NULL THEN now() ELSE refund_requested_at END
                WHERE id=? RETURNING *""",id);
        outbox.add("trip.cancelled",new TripEvent(cancelled));
        dispatch.freeDriver(trip.id());
        return cancelled;
    }
    @PostMapping("/trips/{id}/pickup") @Transactional
    public Trip pickup(@PathVariable UUID id, @Valid @RequestBody ByDriver by) {
        Trip trip=driversTrip(id,by.driverId(),"ASSIGNED");
        Trip picked=update("UPDATE trips SET status='PICKED_UP', picked_up_at=now() WHERE id=? RETURNING *",trip.id());
        outbox.add("trip.picked_up",new TripEvent(picked));
        return picked;
    }
    @PostMapping("/trips/{id}/complete") @Transactional
    public Trip complete(@PathVariable UUID id, @Valid @RequestBody ByDriver by) {
        Trip current=lock(id);
        if (!by.driverId().equals(current.driverId())) throw Errors.conflict("not_your_trip","Trip is not assigned to this driver");
        if (current.status().equals("COMPLETED")) return current;
        Trip trip=driversTrip(id,by.driverId(),"PICKED_UP");
        Trip completed=update("UPDATE trips SET status='COMPLETED', completed_at=now(), paid=(paid OR coalesce(price=0,false)) WHERE id=? RETURNING *",trip.id());
        earnings.settle(completed);
        // Only reached on the change to COMPLETED (a repeat returns above), so a trip is counted once.
        db.update("UPDATE riders r SET completed_trips=r.completed_trips+1, last_completed_at=GREATEST(r.last_completed_at,t.completed_at) FROM trips t WHERE t.id=? AND r.id=t.rider_id",
                completed.id());
        outbox.add("trip.completed",new TripEvent(completed));
        dispatch.freeDriver(trip.id());
        return completed;
    }
    private Trip driversTrip(UUID id, UUID driverId, String expected) {
        Trip trip=lock(id);
        if (!driverId.equals(trip.driverId())) throw Errors.conflict("not_your_trip","Trip is not assigned to this driver");
        if (!trip.status().equals(expected)) throw Errors.conflict("trip_not_"+expected.toLowerCase(),"Trip is "+trip.status());
        return trip;
    }
}
