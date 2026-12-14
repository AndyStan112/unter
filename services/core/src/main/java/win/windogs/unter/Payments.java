package win.windogs.unter;

import jakarta.validation.Valid;
import jakarta.validation.constraints.*;
import java.math.BigDecimal;
import java.sql.ResultSet;
import java.sql.SQLException;
import java.time.Instant;
import java.util.*;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.transaction.annotation.Transactional;
import org.springframework.transaction.support.TransactionSynchronization;
import org.springframework.transaction.support.TransactionSynchronizationManager;
import org.springframework.web.bind.annotation.*;

@RestController
@RequestMapping("/internal/payments")
public class Payments {
    private static final Set<String> REFUND_STATUSES=Set.of("PENDING","REFUNDED");
    private final JdbcTemplate db;
    private final Dispatch dispatch;
    private final Outbox outbox;
    public Payments(JdbcTemplate db, Dispatch dispatch, Outbox outbox) {
        this.db=db; this.dispatch=dispatch; this.outbox=outbox;
    }

    public record Attempt(UUID attemptId, String sessionId, long expiresAt) {}
    public record Result(@NotNull UUID attemptId, @NotBlank String sessionId,
                         @Positive long amount, @Pattern(regexp="open|paid|expired") @NotNull String state) {}
    public record RefundItem(UUID tripId, UUID riderId, String riderName, String zone,
                             String pickupLabel, String dropoffLabel, String tripStatus,
                             BigDecimal amount, String stripeSessionId, Instant paidAt,
                             String refundStatus, Instant refundRequestedAt, Instant refundedAt, String refundedBy) {}
    public record CompleteRefund(@NotBlank @Size(max=200) String refundedBy) {}

    private static RefundItem mapRefund(ResultSet rs, int row) throws SQLException {
        return new RefundItem(rs.getObject("id",UUID.class),rs.getObject("rider_id",UUID.class),rs.getString("rider_name"),
                rs.getString("zone"),rs.getString("pickup_label"),rs.getString("dropoff_label"),rs.getString("status"),
                rs.getBigDecimal("price"),rs.getString("stripe_session_id"),Rows.time(rs,"paid_at"),
                rs.getString("refund_status"),Rows.time(rs,"refund_requested_at"),Rows.time(rs,"refunded_at"),rs.getString("refunded_by"));
    }

    @PostMapping("/{id}") @Transactional
    public Attempt prepare(@PathVariable UUID id) {
        Trips.Trip trip=lock(id);
        if (!trip.status().equals("AWAITING_PAYMENT") || trip.paid() || trip.price()==null || trip.price().signum()<=0)
            throw Errors.conflict("payment_unavailable","This trip is not awaiting payment");
        db.update("""
            INSERT INTO trip_payments(trip_id,attempt_id) VALUES (?,?)
            ON CONFLICT (trip_id) DO UPDATE SET attempt_id=excluded.attempt_id,stripe_session_id=NULL,expired=false,created_at=excluded.created_at
            WHERE trip_payments.expired AND trip_payments.paid_at IS NULL
            """,id,UUID.randomUUID());
        return db.queryForObject("SELECT attempt_id,stripe_session_id,extract(epoch from created_at)::bigint + 82800 AS expires_at FROM trip_payments WHERE trip_id=?",
            (rs,row)->new Attempt(rs.getObject("attempt_id",UUID.class),rs.getString("stripe_session_id"),rs.getLong("expires_at")),id);
    }

    @PutMapping("/{id}") @Transactional
    public Map<String,String> record(@PathVariable UUID id, @Valid @RequestBody Result result) {
        Trips.Trip trip=lock(id);
        if (trip.price()==null || trip.price().movePointRight(2).longValueExact()!=result.amount())
            throw Errors.conflict("invalid_payment","Stripe amount does not match the fare");
        if (!result.state().equals("paid") && !trip.status().equals("AWAITING_PAYMENT"))
            throw Errors.conflict("payment_unavailable","This trip is no longer awaiting payment");
        int matched=db.update("""
            UPDATE trip_payments SET stripe_session_id=?,
              paid_at=CASE WHEN ?='paid' THEN coalesce(paid_at,now()) ELSE paid_at END,
              expired=CASE WHEN ?='expired' AND paid_at IS NULL THEN true ELSE expired END
            WHERE trip_id=? AND attempt_id=? AND (stripe_session_id IS NULL OR stripe_session_id=?)
            """,result.sessionId(),result.state(),result.state(),id,result.attemptId(),result.sessionId());
        if (matched==0) throw Errors.conflict("stale_payment","This attempt is no longer active");
        if (result.state().equals("paid")) {
            if (trip.status().equals("AWAITING_PAYMENT")) {
                Trips.Trip requested=db.query(
                    "UPDATE trips SET paid=true, status='REQUESTED', requested_at=now() WHERE id=? RETURNING *",
                    Trips::map,id).get(0);
                outbox.add("trip.requested",new Trips.TripEvent(requested));
                TransactionSynchronizationManager.registerSynchronization(new TransactionSynchronization() {
                    @Override public void afterCommit() { dispatch.tryMatch(id); }
                });
            } else if (Set.of("CANCELLED","UNMATCHED").contains(trip.status())) {
                // Payment arrived after the rider cancelled: record payment and flag for refund.
                db.update("""
                    UPDATE trips
                    SET paid=true,
                        refund_status=coalesce(refund_status,'PENDING'),
                        refund_requested_at=coalesce(refund_requested_at,now())
                    WHERE id=?""",id);
            } else {
                db.update("UPDATE trips SET paid=true WHERE id=?",id);
            }
        }
        return Map.of("status",result.state());
    }

    @GetMapping("/refunds")
    public List<RefundItem> refunds(@RequestParam(required=false) String status) {
        if (status!=null && !REFUND_STATUSES.contains(status))
            throw Errors.badRequest("invalid_request","Unknown refund status");
        return db.query("""
            SELECT t.id, t.rider_id, r.name AS rider_name, t.zone, t.pickup_label, t.dropoff_label,
                   t.status, t.price, p.stripe_session_id, p.paid_at,
                   t.refund_status, t.refund_requested_at, t.refunded_at, t.refunded_by
            FROM trips t
            JOIN riders r ON r.id = t.rider_id
            LEFT JOIN trip_payments p ON p.trip_id = t.id
            WHERE t.refund_status IS NOT NULL AND (?::text IS NULL OR t.refund_status = ?)
            ORDER BY t.refund_requested_at DESC, t.id
            LIMIT 200""",Payments::mapRefund,status,status);
    }

    @PostMapping("/{id}/refund") @Transactional
    public RefundItem completeRefund(@PathVariable UUID id, @Valid @RequestBody CompleteRefund body) {
        Trips.Trip trip=lock(id);
        if (trip.refundStatus()==null)
            throw Errors.conflict("refund_not_required","This trip does not have a pending refund");
        if (trip.refundStatus().equals("PENDING")) {
            db.update("UPDATE trips SET refund_status='REFUNDED', refunded_at=now(), refunded_by=? WHERE id=?",
                    body.refundedBy().trim(),id);
        }
        return db.queryForObject("""
            SELECT t.id, t.rider_id, r.name AS rider_name, t.zone, t.pickup_label, t.dropoff_label,
                   t.status, t.price, p.stripe_session_id, p.paid_at,
                   t.refund_status, t.refund_requested_at, t.refunded_at, t.refunded_by
            FROM trips t
            JOIN riders r ON r.id = t.rider_id
            LEFT JOIN trip_payments p ON p.trip_id = t.id
            WHERE t.id = ?""",Payments::mapRefund,id);
    }

    private Trips.Trip lock(UUID id) {
        return db.query("SELECT * FROM trips WHERE id=? FOR UPDATE",Trips::map,id)
            .stream().findFirst().orElseThrow(()->Errors.notFound("Trip"));
    }
}
