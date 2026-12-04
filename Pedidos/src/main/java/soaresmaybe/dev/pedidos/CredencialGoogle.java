package soaresmaybe.dev.pedidos;

import org.springframework.http.HttpStatus;
import org.springframework.security.oauth2.jwt.Jwt;
import org.springframework.security.oauth2.jwt.JwtException;
import org.springframework.security.oauth2.jwt.NimbusJwtDecoder;
import org.springframework.stereotype.Component;
import org.springframework.web.server.ResponseStatusException;

@Component
class CredencialGoogle {
    private final NimbusJwtDecoder decoder;

    CredencialGoogle() {
        this(NimbusJwtDecoder.withJwkSetUri("https://www.googleapis.com/oauth2/v3/certs").build());
    }

    CredencialGoogle(NimbusJwtDecoder decoder) {
        this.decoder = decoder;
    }

    String identificar(String credential, String clientId, String nonce) {
        Jwt jwt;
        try {
            jwt = decoder.decode(credential);
        } catch (JwtException e) {
            throw invalida();
        }
        return verificar(jwt, clientId, nonce);
    }

    private static String verificar(Jwt jwt, String clientId, String nonce) {
        String issuer = jwt.getClaimAsString("iss");
        String subject = jwt.getSubject();
        String azp = jwt.getClaimAsString("azp");
        var audience = jwt.getAudience();
        if (!("https://accounts.google.com".equals(issuer) || "accounts.google.com".equals(issuer))
                || audience == null || !audience.contains(clientId)
                || ((audience.size() > 1 || azp != null) && !clientId.equals(azp))
                || jwt.getExpiresAt() == null || nonce == null || !nonce.equals(jwt.getClaimAsString("nonce"))
                || subject == null || subject.isBlank() || subject.length() > 248) {
            throw invalida();
        }
        return "google:" + subject;
    }

    private static ResponseStatusException invalida() {
        return new ResponseStatusException(HttpStatus.UNAUTHORIZED, "Credencial Google inválida");
    }
}
