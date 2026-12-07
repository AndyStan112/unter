package win.windogs.unter;

import jakarta.validation.Valid;
import jakarta.validation.constraints.*;
import java.time.Instant;
import java.util.*;
import org.springframework.dao.DuplicateKeyException;
import org.springframework.http.HttpStatus;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.core.RowMapper;
import org.springframework.transaction.annotation.Transactional;
import org.springframework.web.bind.annotation.*;

/**
 * Clerk accounts. Only the gateway reaches /internal/: it authenticates the Clerk session and
 * passes the verified subject and email. The reader login is refused here by Auth.
 */
@RestController
public class Accounts {
    private final JdbcTemplate db;
    public Accounts(JdbcTemplate db) { this.db=db; }

    public record RoleRequest(UUID id, String subject, String email, String role, String note, String status,
                              Instant createdAt, Instant decidedAt, String decidedBy) {}
    public record NewRoleRequest(@NotBlank @Size(max=200) String subject, @NotBlank @Email @Size(max=320) String email,
                                 @NotNull @Pattern(regexp="driver|admin") String role, @Size(max=500) String note) {}
    public record Decision(@NotNull @Pattern(regexp="approved|rejected|revoked") String decision,
                           @NotBlank @Size(max=320) String decidedBy) {}
    private static final RowMapper<RoleRequest> ROW=(rs,i)->new RoleRequest(rs.getObject("id",UUID.class),
            rs.getString("clerk_subject"),rs.getString("email"),rs.getString("role"),rs.getString("note"),
            rs.getString("status"),Rows.time(rs,"created_at"),Rows.time(rs,"decided_at"),rs.getString("decided_by"));

    /** The account's ride profiles and the roles granted by approved requests. */
    @GetMapping("/internal/accounts")
    public Map<String,Object> account(@RequestHeader("X-Unter-Clerk-Subject") String subject) {
        Map<String,Object> profiles=new LinkedHashMap<>();
        db.query("SELECT id,name FROM riders WHERE clerk_subject=?", rs -> {
            profiles.put("passenger",Map.of("id",rs.getObject("id"),"name",rs.getString("name")));
        },subject);
        db.query("SELECT id,name FROM drivers WHERE clerk_subject=?", rs -> {
            profiles.put("driver",Map.of("id",rs.getObject("id"),"name",rs.getString("name")));
        },subject);
        List<String> roles=db.queryForList("SELECT role FROM role_requests WHERE clerk_subject=? AND status='approved' ORDER BY role",
                String.class,subject);
        return Map.of("profiles",profiles,"roles",roles);
    }

    @GetMapping("/internal/role-requests")
    public List<RoleRequest> list(@RequestParam(required=false) String subject,
                                  @RequestParam(required=false) @Pattern(regexp="pending|approved|rejected|revoked") String status) {
        return db.query("SELECT * FROM role_requests WHERE (?::text IS NULL OR clerk_subject=?) AND (?::text IS NULL OR status=?) "+
                "ORDER BY (status='pending') DESC, created_at DESC LIMIT 200",ROW,subject,subject,status,status);
    }

    @PostMapping("/internal/role-requests") @ResponseStatus(HttpStatus.CREATED)
    public RoleRequest request(@Valid @RequestBody NewRoleRequest request) {
        UUID id=UUID.randomUUID();
        String note=request.note()==null || request.note().isBlank() ? null : request.note().strip();
        try {
            db.update("INSERT INTO role_requests(id,clerk_subject,email,role,note) VALUES (?,?,?,?,?)",
                    id,request.subject(),request.email().toLowerCase(Locale.ROOT),request.role(),note);
        } catch (DuplicateKeyException e) {
            throw Errors.conflict("request_exists","You already have a pending or approved "+request.role()+" request");
        }
        return get(id);
    }

    /** pending → approved or rejected; approved → revoked. Anything else is a conflict. */
    @PostMapping("/internal/role-requests/{id}/decision") @Transactional
    public RoleRequest decide(@PathVariable UUID id, @Valid @RequestBody Decision decision) {
        String from=decision.decision().equals("revoked") ? "approved" : "pending";
        int changed=db.update("UPDATE role_requests SET status=?, decided_at=now(), decided_by=? WHERE id=? AND status=?",
                decision.decision(),decision.decidedBy().toLowerCase(Locale.ROOT),id,from);
        RoleRequest current=get(id);
        if (changed==0)
            throw Errors.conflict("already_decided","This request is already "+current.status());
        return current;
    }

    private RoleRequest get(UUID id) {
        return db.query("SELECT * FROM role_requests WHERE id=?",ROW,id).stream().findFirst()
                .orElseThrow(()->Errors.notFound("Role request"));
    }
}
