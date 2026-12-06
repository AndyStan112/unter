package win.windogs.unter;

import java.util.LinkedHashMap;
import java.util.Map;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.web.bind.annotation.*;

@RestController
public class Accounts {
    private final JdbcTemplate db;
    public Accounts(JdbcTemplate db) { this.db=db; }

    @GetMapping("/internal/accounts")
    public Map<String,Object> profiles(@RequestHeader("X-Unter-Clerk-Subject") String subject) {
        Map<String,Object> profiles=new LinkedHashMap<>();
        db.query("SELECT id,name FROM riders WHERE clerk_subject=?", rs -> {
            profiles.put("passenger",Map.of("id",rs.getObject("id"),"name",rs.getString("name")));
        },subject);
        db.query("SELECT id,name FROM drivers WHERE clerk_subject=?", rs -> {
            profiles.put("driver",Map.of("id",rs.getObject("id"),"name",rs.getString("name")));
        },subject);
        return profiles;
    }
}
