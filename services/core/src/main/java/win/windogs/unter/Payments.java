package win.windogs.unter;

import jakarta.validation.Valid;
import jakarta.validation.constraints.*;
import java.util.UUID;
import java.util.Map;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.transaction.annotation.Transactional;
import org.springframework.web.bind.annotation.*;

@RestController
@RequestMapping("/internal/payments")
public class Payments {
    private final JdbcTemplate db;
    public Payments(JdbcTemplate db) { this.db=db; }

    public record Attempt(UUID attemptId, String sessionId, long expiresAt) {}
    public record Result(@NotNull UUID attemptId, @NotBlank String sessionId,
                         @Positive long amount, @Pattern(regexp="open|paid|expired") @NotNull String state) {}

    @PostMapping("/{id}") @Transactional
    public Attempt prepare(@PathVariable UUID id) {
        Trips.Trip trip=lock(id);
        if (!trip.status().equals("COMPLETED") || trip.paid() || trip.price()==null || trip.price().signum()<=0)
            throw Errors.conflict("payment_unavailable","This trip does not have an outstanding fare");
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
        if (!trip.status().equals("COMPLETED") || trip.price()==null ||
                trip.price().movePointRight(2).longValueExact()!=result.amount())
            throw Errors.conflict("invalid_payment","Stripe amount does not match the fare");
        int matched=db.update("""
            UPDATE trip_payments SET stripe_session_id=?,
              paid_at=CASE WHEN ?='paid' THEN coalesce(paid_at,now()) ELSE paid_at END,
              expired=CASE WHEN ?='expired' AND paid_at IS NULL THEN true ELSE expired END
            WHERE trip_id=? AND attempt_id=? AND (stripe_session_id IS NULL OR stripe_session_id=?)
            """,result.sessionId(),result.state(),result.state(),id,result.attemptId(),result.sessionId());
        if (matched==0) throw Errors.conflict("stale_payment","This attempt is no longer active");
        if (result.state().equals("paid")) db.update("UPDATE trips SET paid=true WHERE id=?",id);
        return Map.of("status",result.state());
    }

    private Trips.Trip lock(UUID id) {
        return db.query("SELECT * FROM trips WHERE id=? FOR UPDATE",Trips::map,id)
            .stream().findFirst().orElseThrow(()->Errors.notFound("Trip"));
    }
}
