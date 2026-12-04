package soaresmaybe.dev.pedidos;

import jakarta.servlet.http.HttpServletRequest;
import jakarta.servlet.http.HttpServletResponse;
import jakarta.servlet.http.HttpSession;
import java.security.Principal;
import java.util.List;
import java.util.UUID;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.http.HttpStatus;
import org.springframework.security.authentication.UsernamePasswordAuthenticationToken;
import org.springframework.security.core.context.SecurityContextHolder;
import org.springframework.security.web.context.HttpSessionSecurityContextRepository;
import org.springframework.security.web.csrf.CsrfToken;
import org.springframework.web.bind.annotation.*;
import org.springframework.web.server.ResponseStatusException;

@RestController
@RequestMapping("/auth")
class SessaoController {
    record Sessao(String cliente, String clientId, String nonce, String csrf) {}
    record Login(String credential) {}
    private static final String NONCE = "google.login.nonce";
    private final String clientId;
    private final CredencialGoogle google;
    private final HttpSessionSecurityContextRepository sessoes;

    SessaoController(@Value("${google.client-id}") String clientId, CredencialGoogle google,
            HttpSessionSecurityContextRepository sessoes) {
        this.clientId = clientId;
        this.google = google;
        this.sessoes = sessoes;
    }

    @GetMapping("/sessao")
    Sessao consultar(Principal usuario, HttpSession session, CsrfToken csrf) {
        String nonce = null;
        if (usuario == null && !clientId.isBlank()) {
            synchronized (session) {
                nonce = (String) session.getAttribute(NONCE);
                if (nonce == null) {
                    nonce = UUID.randomUUID().toString();
                    session.setAttribute(NONCE, nonce);
                }
            }
        }
        return new Sessao(usuario == null ? null : usuario.getName(), clientId, nonce, csrf.getToken());
    }

    @PostMapping("/google")
    @ResponseStatus(HttpStatus.NO_CONTENT)
    void entrar(@RequestBody Login login, HttpServletRequest request, HttpServletResponse response) {
        if (clientId.isBlank()) throw new ResponseStatusException(HttpStatus.SERVICE_UNAVAILABLE);
        var session = request.getSession(false);
        if (session == null || login.credential() == null || login.credential().isBlank()) {
            throw new ResponseStatusException(HttpStatus.UNAUTHORIZED);
        }
        String nonce = (String) session.getAttribute(NONCE);
        if (nonce == null) throw new ResponseStatusException(HttpStatus.UNAUTHORIZED);
        String cliente = google.identificar(login.credential(), clientId, nonce);
        session.invalidate();
        var context = SecurityContextHolder.createEmptyContext();
        context.setAuthentication(UsernamePasswordAuthenticationToken.authenticated(cliente, null, List.of()));
        SecurityContextHolder.setContext(context);
        sessoes.saveContext(context, request, response);
    }
}
