package soaresmaybe.dev.pedidos;

import static org.assertj.core.api.Assertions.assertThat;
import static org.mockito.ArgumentMatchers.*;
import static org.mockito.Mockito.doAnswer;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

import java.net.CookieManager;
import java.net.URI;
import java.net.http.*;
import java.time.Instant;
import java.util.Date;
import java.util.Map;
import java.util.UUID;
import org.junit.jupiter.api.Test;
import org.springframework.amqp.core.Message;
import org.springframework.amqp.rabbit.connection.CorrelationData;
import org.springframework.amqp.rabbit.core.RabbitTemplate;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.context.ApplicationContext;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.boot.test.web.server.LocalServerPort;
import org.springframework.boot.test.context.TestConfiguration;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Primary;
import com.nimbusds.jose.JWSAlgorithm;
import com.nimbusds.jose.JWSHeader;
import com.nimbusds.jose.crypto.RSASSASigner;
import com.nimbusds.jose.jwk.RSAKey;
import com.nimbusds.jose.jwk.gen.RSAKeyGenerator;
import com.nimbusds.jwt.JWTClaimsSet;
import com.nimbusds.jwt.SignedJWT;
import org.springframework.security.oauth2.jwt.Jwt;
import org.springframework.security.oauth2.jwt.JwtDecoder;
import org.springframework.security.oauth2.jwt.NimbusJwtDecoder;
import org.springframework.test.context.bean.override.mockito.MockitoBean;
import org.springframework.test.context.DynamicPropertyRegistry;
import org.springframework.test.context.DynamicPropertySource;
import org.springframework.data.redis.core.StringRedisTemplate;
import redis.embedded.RedisServer;

@SpringBootTest(webEnvironment = SpringBootTest.WebEnvironment.RANDOM_PORT,
        properties = {"spring.rabbitmq.listener.simple.auto-startup=false",
                "pedidos.outbox.inicio-ms=3600000",
                "spring.security.oauth2.resourceserver.jwt.issuer-uri=https://issuer.test",
                "google.client-id=loja.apps.googleusercontent.com"})
class PedidosApplicationTests {
    static RedisServer servidor;
    @Autowired StringRedisTemplate redis;

    @DynamicPropertySource
    static void iniciarRedis(DynamicPropertyRegistry props) throws Exception {
        int porta;
        try (var socket = new java.net.ServerSocket(0)) { porta = socket.getLocalPort(); }
        servidor = RedisServer.newRedisServer().port(porta).setting("bind 127.0.0.1")
                .setting("save \"\"").build();
        servidor.start();
        props.add("spring.data.redis.port", () -> porta);
    }

    @org.junit.jupiter.api.AfterAll
    static void pararRedis() throws Exception {
        if (servidor != null) servidor.stop();
    }
    private final com.rabbitmq.client.Channel canal = org.mockito.Mockito.mock(com.rabbitmq.client.Channel.class);
    @LocalServerPort int port;
    @MockitoBean Catalogo catalogo;
    @MockitoBean JwtDecoder decoder;
    @MockitoBean RabbitTemplate rabbit;
    @Autowired ApplicationContext context;
    @Autowired tools.jackson.databind.ObjectMapper json;
    @Autowired ResultadosPedido resultados;
    @Autowired PublicadorOrderPayment publicador;
    final HttpClient http = HttpClient.newHttpClient();

    @TestConfiguration
    static class GoogleDeTeste {
        @Bean RSAKey chave() throws Exception { return new RSAKeyGenerator(2048).generate(); }

        @Bean @Primary
        CredencialGoogle credencialDeTeste(RSAKey chave) throws Exception {
            return new CredencialGoogle(NimbusJwtDecoder.withPublicKey(chave.toRSAPublicKey()).build());
        }
    }

    @Autowired RSAKey chave;

    private String assinar(String nonce, String audiencia, String emissor, Instant expira) throws Exception {
        var claims = new JWTClaimsSet.Builder().subject("123").issuer(emissor).audience(audiencia)
                .expirationTime(Date.from(expira)).claim("nonce", nonce).build();
        var token = new SignedJWT(new JWSHeader(JWSAlgorithm.RS256), claims);
        token.sign(new RSASSASigner(chave));
        return token.serialize();
    }

    @Test
    void loginCompraELogoutUsamSessaoECsrf() throws Exception {
        var cookies = new CookieManager();
        var navegador = HttpClient.newBuilder().cookieHandler(cookies).build();
        var base = "http://localhost:" + port;
        var sessao = HttpRequest.newBuilder(URI.create(base + "/auth/sessao")).build();
        var antes = json.readTree(navegador.send(sessao, HttpResponse.BodyHandlers.ofString()).body());
        String nonce = antes.get("nonce").asString();
        String idAnterior = cookies.getCookieStore().getCookies().getFirst().getValue();
        String audiencia = antes.get("clientId").asString();
        String emissor = "https://accounts.google.com";
        Instant expira = Instant.now().plusSeconds(300);
        var login = HttpRequest.newBuilder(URI.create(base + "/auth/google"))
                .header("Content-Type", "application/json")
                .POST(HttpRequest.BodyPublishers.ofString("{}"));
        assertThat(navegador.send(login.build(), HttpResponse.BodyHandlers.discarding()).statusCode()).isEqualTo(403);
        login.header("X-CSRF-TOKEN", antes.get("csrf").asString());
        for (var invalido : new String[]{"invalido", assinar(nonce, "outra-loja", emissor, expira),
                assinar("outra-sessao", audiencia, emissor, expira), assinar(nonce, audiencia, "https://outro.test", expira),
                assinar(nonce, audiencia, emissor, Instant.now().minusSeconds(300))}) {
            login.POST(HttpRequest.BodyPublishers.ofString(json.writeValueAsString(Map.of("credential", invalido))));
            assertThat(navegador.send(login.build(), HttpResponse.BodyHandlers.discarding()).statusCode()).isEqualTo(401);
        }
        var valido = assinar(nonce, audiencia, emissor, expira);
        login.POST(HttpRequest.BodyPublishers.ofString(json.writeValueAsString(Map.of("credential", valido))));
        var ok = navegador.send(login.build(), HttpResponse.BodyHandlers.discarding());
        assertThat(ok.statusCode()).isEqualTo(204);
        assertThat(ok.headers().firstValue("set-cookie").orElseThrow())
                .contains("JSESSIONID=", "HttpOnly").doesNotContain(idAnterior);
        var atual = json.readTree(navegador.send(sessao, HttpResponse.BodyHandlers.ofString()).body());
        assertThat(atual.get("cliente").asString()).isEqualTo("google:123");
        String csrf = atual.get("csrf").asString();
        var compra = request("").POST(HttpRequest.BodyPublishers.ofString("""
                {"itens":[{"produtoId":"bosque","quantidade":1}]}
                """));
        assertThat(navegador.send(compra.build(), HttpResponse.BodyHandlers.discarding()).statusCode()).isEqualTo(403);
        when(catalogo.disponiveis()).thenReturn(Map.of("bosque", new Catalogo.Produto("bosque", "Caderno", 3900, 2)));
        doAnswer(call -> {
            CorrelationData dado = call.getArgument(3);
            dado.getFuture().complete(new CorrelationData.Confirm(true, null));
            return null;
        }).when(rabbit).send(eq("ORDER.PAYMENT"), eq(""), any(Message.class), any(CorrelationData.class));
        assertThat(navegador.send(compra.header("X-CSRF-TOKEN", csrf).build(), HttpResponse.BodyHandlers.discarding())
                .statusCode()).isEqualTo(202);
        publicador.escoar();
        assertThat(navegador.send(request("").build(), HttpResponse.BodyHandlers.ofString()).body()).contains("bosque");
        var sair = HttpRequest.newBuilder(URI.create(base + "/auth/logout")).header("X-CSRF-TOKEN", csrf)
                .POST(HttpRequest.BodyPublishers.noBody()).build();
        assertThat(navegador.send(sair, HttpResponse.BodyHandlers.discarding()).statusCode()).isEqualTo(204);
        assertThat(navegador.send(request("").build(), HttpResponse.BodyHandlers.discarding()).statusCode()).isEqualTo(401);
    }

    @Test
    void criaUmaVezComPrecoDoCatalogoEIsolaPorComprador() throws Exception {
        when(catalogo.disponiveis()).thenReturn(Map.of("bosque", new Catalogo.Produto("bosque", "Caderno", 3900, 2)));
        for (String cliente : new String[]{"alice", "bob"}) {
            when(decoder.decode(cliente)).thenReturn(Jwt.withTokenValue(cliente).header("alg", "RS256")
                    .subject(cliente).build());
        }
        String compra = """
                {"itens":[{"produtoId":"bosque","quantidade":2}]}
                """;
        String id = UUID.randomUUID().toString();
        doAnswer(call -> {
            Message mensagem = call.getArgument(2);
            var envelope = json.readTree(mensagem.getBody());
            assertThat(mensagem.getMessageProperties().getMessageId()).isEqualTo(envelope.get("messageId").asString()).isNotEqualTo(id);
            assertThat(mensagem.getMessageProperties().getCorrelationId()).isEqualTo(id);
            assertThat(envelope.get("correlationId").asString()).isEqualTo(id);
            assertThat(mensagem.getMessageProperties().getType()).isEqualTo("ORDER.PAYMENT");
            assertThat(envelope.get("payload")).isEqualTo(json.readTree("""
                    {"pedidoId":"%s","clienteId":"alice","totalCentavos":7800,
                     "itens":[{"produtoId":"bosque","titulo":"Caderno","quantidade":2,"valorUnitarioCentavos":3900}]}
                    """.formatted(id)));
            CorrelationData confirmacao = call.getArgument(3);
            confirmacao.getFuture().complete(new CorrelationData.Confirm(true, null));
            return null;
        }).when(rabbit).send(eq("ORDER.PAYMENT"), eq(""), any(Message.class), any(CorrelationData.class));
        var criar = request("").header("Authorization", "Bearer alice").header("Idempotency-Key", id)
                .POST(HttpRequest.BodyPublishers.ofString(compra)).build();
        assertThat(enviar(request("").build()).statusCode()).isEqualTo(401);
        var primeiro = enviar(criar);
        assertThat(primeiro.statusCode()).isEqualTo(202);
        assertThat(primeiro.headers().firstValue("Location")).contains("/pedidos/" + id);
        assertThat(primeiro.body()).contains("\"totalCentavos\":7800", "\"status\":\"CRIADA\"");
        assertThat(enviar(criar).statusCode()).isEqualTo(200);
        verify(rabbit, org.mockito.Mockito.never()).send(eq("ORDER.PAYMENT"), eq(""), any(Message.class), any(CorrelationData.class));
        publicador.escoar();
        verify(rabbit).send(eq("ORDER.PAYMENT"), eq(""), any(Message.class), any(CorrelationData.class));
        assertThat(enviar(request("/" + id).header("Authorization", "Bearer bob").build()).statusCode()).isEqualTo(404);
        assertThat(enviar(request("").header("Authorization", "Bearer bob").build()).body()).isEqualTo("[]");
        assertThat(enviar(request("/" + id).header("Authorization", "Bearer alice").build()).body()).isEqualTo(primeiro.body());
        var confirmado = new Message(json.writeValueAsBytes(Map.of("pedidoId", id, "clienteId", "alice",
                "totalCentavos", 7800, "status", "CONFIRMADO")));
        resultados.pagamentoConfirmado(confirmado, canal);
        resultados.pagamentoConfirmado(confirmado, canal);
        assertThat(enviar(request("/" + id).header("Authorization", "Bearer alice").build()).body()).contains("EM_SEPARACAO");
        assertThat(enviar(request("").header("Authorization", "Bearer alice").build()).body()).contains("EM_SEPARACAO");
        assertThat(enviar(criar).body()).contains("EM_SEPARACAO");
        for (var caso : Map.of(0, 400, 3, 409).entrySet()) {
            var invalida = request("").header("Authorization", "Bearer alice")
                    .POST(HttpRequest.BodyPublishers.ofString(compra.replace(":2", ":" + caso.getKey()))).build();
            assertThat(enviar(invalida).statusCode()).isEqualTo(caso.getValue());
        }
    }

    @Test
    void exibeRecusaDeReservaMesmoSeChegarAntesDoRegistroLocal() throws Exception {
        var id = UUID.randomUUID();
        String cliente = "cliente-recusa";
        when(decoder.decode(cliente)).thenReturn(Jwt.withTokenValue(cliente).header("alg", "RS256").subject(cliente).build());
        when(catalogo.disponiveis()).thenReturn(Map.of("solar", new Catalogo.Produto("solar", "Caderno Solar", 5000, 1)));
        var recusa = new Message(json.writeValueAsBytes(Map.of("pedidoId", id, "clienteId", cliente,
                "status", "RECUSADA", "produtoIndisponivel", "solar")));
        resultados.reservaRecusada(recusa, canal);
        doAnswer(call -> {
            CorrelationData dado = call.getArgument(3);
            dado.getFuture().complete(new CorrelationData.Confirm(true, null));
            return null;
        }).when(rabbit).send(eq("ORDER.PAYMENT"), eq(""), any(Message.class), any(CorrelationData.class));
        var criar = request("").header("Authorization", "Bearer " + cliente).header("Idempotency-Key", id.toString())
                .POST(HttpRequest.BodyPublishers.ofString("{\"itens\":[{\"produtoId\":\"solar\",\"quantidade\":1}]}")).build();
        var primeiro = enviar(criar);
        assertThat(primeiro.statusCode()).isEqualTo(202);
        publicador.escoar();
        assertThat(primeiro.body()).contains("\"status\":\"RECUSADA_POR_ESTOQUE\"", "\"produtoIndisponivel\":\"solar\"");
        resultados.reservaRecusada(recusa, canal);
        assertThat(enviar(request("/" + id).header("Authorization", "Bearer " + cliente).build()).body()).isEqualTo(primeiro.body());
        assertThat(enviar(request("").header("Authorization", "Bearer " + cliente).build()).body()).contains(primeiro.body());
        assertThat(enviar(criar).body()).isEqualTo(primeiro.body());
        verify(rabbit).send(eq("ORDER.PAYMENT"), eq(""), any(Message.class), any(CorrelationData.class));
    }

    @Test
    void falhaEExpiracaoSaoTerminaisMesmoComReentregas() throws Exception {
        for (var caso : Map.of("FALHOU", "PAGAMENTO_RECUSADO", "EXPIRADO", "PAGAMENTO_EXPIRADO").entrySet()) {
            var id = UUID.randomUUID();
            var pedido = new Pedido(id, Instant.now(), "CRIADA", 100, java.util.List.of(), null);
            var evento = new Message(json.writeValueAsBytes(Map.of("pedidoId", id, "clienteId", "cliente",
                    "totalCentavos", 100, "status", caso.getKey())));
            resultados.pagamentoFalhou(evento, canal);
            resultados.pagamentoFalhou(evento, canal);
            var tardia = new Message(json.writeValueAsBytes(Map.of("pedidoId", id, "clienteId", "cliente",
                    "totalCentavos", 100, "status", "CONFIRMADO")));
            var canalTardia = org.mockito.Mockito.mock(com.rabbitmq.client.Channel.class);
            resultados.pagamentoConfirmado(tardia, canalTardia);
            verify(canalTardia).basicReject(tardia.getMessageProperties().getDeliveryTag(), true);
            org.mockito.Mockito.verifyNoMoreInteractions(canalTardia);
            assertThat(resultados.atualizar("cliente", pedido).status()).isEqualTo(caso.getValue());
            assertThat(resultados.atualizar("outro", pedido)).isEqualTo(pedido);
        }
    }

    @Test
    void replicasCompartilhamRecibos() throws Exception {
        var id = UUID.randomUUID();
        var pedido = new Pedido(id, Instant.now(), "CRIADA", 100, java.util.List.of(), null);
        var resultado = new ResultadosPedido.Evento(id, "cliente", 100L, "CONFIRMADO", null);
        var envelope = new Envelope<>(UUID.randomUUID(), id, "PAYMENT.CONFIRMED", 1, Instant.now(), resultado);
        var mensagem = new Message(json.writeValueAsBytes(envelope));
        new ResultadosPedido(json, redis).pagamentoConfirmado(mensagem, canal);
        var recuperado = new ResultadosPedido(json, redis);
        for (int i = 0; i < 5; i++) recuperado.pagamentoConfirmado(mensagem, canal);
        assertThat(recuperado.atualizar("cliente", pedido).status()).isEqualTo("EM_SEPARACAO");
        assertThat(redis.hasKey("pedidos:recibo:" + envelope.messageId())).isTrue();
    }

    @Test
    void recuperaOutboxERepeteMesmoEventoAposNack() throws Exception {
        var pedido = new Pedido(UUID.randomUUID(), Instant.now(), "CRIADA", 100, java.util.List.of(), null);
        var registro = new OutboxPedidos.Registro("cliente", pedido);
        new OutboxPedidos(json, redis).aceitar(registro);
        var recuperada = new OutboxPedidos(json, redis);
        var broker = org.mockito.Mockito.mock(RabbitTemplate.class);
        var mensagens = new java.util.ArrayList<Message>();
        doAnswer(call -> {
            mensagens.add(call.getArgument(2));
            CorrelationData confirmacao = call.getArgument(3);
            confirmacao.getFuture().complete(new CorrelationData.Confirm(mensagens.size() > 1, null));
            return null;
        }).when(broker).send(eq("ORDER.PAYMENT"), eq(""), any(Message.class), any(CorrelationData.class));
        new PublicadorOrderPayment(broker, json, recuperada, "ORDER.PAYMENT").escoar();
        recuperada = new OutboxPedidos(json, redis);
        assertThat(recuperada.proximo()).isNull();
        redis.opsForZSet().add("pedidos:pendentes", pedido.id().toString(), 0);
        new PublicadorOrderPayment(broker, json, recuperada, "ORDER.PAYMENT").escoar();
        assertThat(mensagens).hasSize(2);
        assertThat(json.readTree(mensagens.get(0).getBody())).isEqualTo(json.readTree(mensagens.get(1).getBody()));
        recuperada = new OutboxPedidos(json, redis);
        assertThat(recuperada.proximo()).isNull();
        assertThat(recuperada.buscar(pedido.id())).isEqualTo(registro);
    }

    @Test
    void iniciaSemFonteDeDados() {
        assertThat(context.getBeanNamesForType(javax.sql.DataSource.class)).isEmpty();
    }

    private HttpRequest.Builder request(String caminho) {
        return HttpRequest.newBuilder(URI.create("http://localhost:" + port + "/pedidos" + caminho))
                .header("Content-Type", "application/json");
    }

    private HttpResponse<String> enviar(HttpRequest req) throws Exception {
        return http.send(req, HttpResponse.BodyHandlers.ofString());
    }
}
