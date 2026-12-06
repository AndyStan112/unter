package win.windogs.unter;

import jakarta.validation.Valid;
import jakarta.validation.constraints.*;
import java.time.Instant;
import java.util.*;
import org.springframework.http.HttpStatus;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.web.bind.annotation.*;

@RestController
public class Riders {
    private final JdbcTemplate db;
    public Riders(JdbcTemplate db) { this.db=db; }
    /** completedTrips and lastCompletedAt are kept by trip completion (Trips.complete). */
    public record Rider(UUID id, String name, Instant createdAt, int completedTrips, Instant lastCompletedAt) {}
    public record NewRider(@NotBlank @Size(max=80) String name) {}

    @PostMapping("/riders") @ResponseStatus(HttpStatus.CREATED)
    public Rider create(@Valid @RequestBody NewRider rider, @RequestHeader(value="X-Unter-Clerk-Subject", required=false) String subject) {
        UUID id=UUID.randomUUID();
        int inserted=db.update("INSERT INTO riders(id,name,clerk_subject) VALUES (?,?,?) ON CONFLICT (clerk_subject) DO NOTHING",id,rider.name(),subject);
        if (inserted==0)
            return get(db.queryForObject("SELECT id FROM riders WHERE clerk_subject=?",UUID.class,subject));
        return get(id);
    }
    @GetMapping("/riders/{id}") public Rider get(@PathVariable UUID id) {
        return db.query("SELECT * FROM riders WHERE id=?",(rs,i)->new Rider(rs.getObject("id",UUID.class),rs.getString("name"),
                Rows.time(rs,"created_at"),rs.getInt("completed_trips"),Rows.time(rs,"last_completed_at")),id).stream().findFirst().orElseThrow(()->Errors.notFound("Rider"));
    }
}
