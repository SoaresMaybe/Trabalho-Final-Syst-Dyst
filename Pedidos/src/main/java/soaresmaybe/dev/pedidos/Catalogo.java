package soaresmaybe.dev.pedidos;

import java.time.Duration;
import java.util.Arrays;
import java.util.Map;
import java.util.function.Function;
import java.util.stream.Collectors;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.http.HttpStatus;
import org.springframework.http.client.SimpleClientHttpRequestFactory;
import org.springframework.stereotype.Component;
import org.springframework.web.client.RestClient;
import org.springframework.web.client.RestClientException;
import org.springframework.web.server.ResponseStatusException;

@Component
class Catalogo {
    record Produto(String id, String name, long price, int stock) {}
    private final RestClient http;

    Catalogo(@Value("${catalogo.url}") String url) {
        var factory = new SimpleClientHttpRequestFactory();
        factory.setConnectTimeout(Duration.ofSeconds(3));
        factory.setReadTimeout(Duration.ofSeconds(5));
        http = RestClient.builder().baseUrl(url).requestFactory(factory).build();
    }

    Map<String, Produto> disponiveis() {
        try {
            var produtos = http.get().uri("/produtos").retrieve().body(Produto[].class);
            if (produtos != null) {
                return Arrays.stream(produtos).collect(Collectors.toMap(Produto::id, Function.identity()));
            }
        } catch (RestClientException e) {
            throw new ResponseStatusException(HttpStatus.SERVICE_UNAVAILABLE, "Catálogo indisponível", e);
        }
        throw new ResponseStatusException(HttpStatus.SERVICE_UNAVAILABLE, "Catálogo sem resposta");
    }
}
