package soaresmaybe.dev.pedidos;

import com.rabbitmq.client.Channel;
import java.io.IOException;
import java.time.Instant;
import java.util.List;
import java.util.UUID;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.amqp.core.Message;
import org.springframework.amqp.rabbit.annotation.RabbitListener;
import org.springframework.stereotype.Component;
import org.springframework.data.redis.core.StringRedisTemplate;
import org.springframework.data.redis.core.script.DefaultRedisScript;
import tools.jackson.core.JacksonException;
import tools.jackson.databind.ObjectMapper;

@Component
class ResultadosPedido {
    private static final Logger log = LoggerFactory.getLogger(ResultadosPedido.class);
    @com.fasterxml.jackson.annotation.JsonPropertyOrder(alphabetic = true)
    record Evento(UUID pedidoId, String clienteId, Long totalCentavos, String status, String produtoIndisponivel) {}
    private record Recibo(UUID messageId, Evento evento) {}

    private final ObjectMapper json;
    private final StringRedisTemplate redis;
    private static final DefaultRedisScript<Long> REGISTRAR = new DefaultRedisScript<>("""
            local resultado = redis.call('GET', KEYS[1])
            local recibo = redis.call('GET', KEYS[2])
            if (resultado and resultado ~= ARGV[1]) or (recibo and recibo ~= ARGV[1]) then return 0 end
            redis.call('MSET', KEYS[1], ARGV[1], KEYS[2], ARGV[1])
            return 1
            """, Long.class);

    ResultadosPedido(ObjectMapper json, StringRedisTemplate redis) {
        this.json = json;
        this.redis = redis;
    }

    @RabbitListener(queues = "${FILA_PEDIDOS_CONFIRMADO:pedidos.pagamento-confirmado}", ackMode = "MANUAL")
    public void pagamentoConfirmado(Message mensagem, Channel canal) throws IOException {
        consumir(mensagem, canal, "PAYMENT.CONFIRMED");
    }

    @RabbitListener(queues = "${FILA_PEDIDOS_FALHOU:pedidos.pagamento-falhou}", ackMode = "MANUAL")
    public void pagamentoFalhou(Message mensagem, Channel canal) throws IOException {
        consumir(mensagem, canal, "PAYMENT.FAILED");
    }

    @RabbitListener(queues = "${FILA_PEDIDOS_RECUSADA:pedidos.reserva-recusada}", ackMode = "MANUAL")
    public void reservaRecusada(Message mensagem, Channel canal) throws IOException {
        consumir(mensagem, canal, "ESTOQUE.RESERVA.RESULTADO");
    }

    private void consumir(Message mensagem, Channel canal, String tipo) throws IOException {
        var props = mensagem.getMessageProperties();
        try {
            var recibo = ler(mensagem, tipo);
            validar(recibo.evento(), tipo);
            registrar(recibo);
        } catch (RuntimeException falha) {
            log.warn("Falha de consumo fila={} id={} pedido={}: {}", props.getConsumerQueue(),
                    props.getMessageId(), props.getCorrelationId(), falha.toString());
            canal.basicReject(props.getDeliveryTag(), true);
            return;
        }
        canal.basicAck(props.getDeliveryTag(), false);
    }

    private static void validar(Evento evento, String tipo) {
        boolean valido = switch (tipo) {
            case "PAYMENT.CONFIRMED" -> "CONFIRMADO".equals(evento.status())
                    && evento.totalCentavos() != null && evento.totalCentavos() >= 0;
            case "PAYMENT.FAILED" -> ("FALHOU".equals(evento.status()) || "EXPIRADO".equals(evento.status()))
                    && evento.totalCentavos() != null && evento.totalCentavos() >= 0;
            case "ESTOQUE.RESERVA.RESULTADO" -> "RECUSADA".equals(evento.status())
                    && evento.produtoIndisponivel() != null && !evento.produtoIndisponivel().isBlank()
                    && evento.produtoIndisponivel().length() <= 64;
            default -> false;
        };
        if (!valido) throw new IllegalArgumentException("Resultado inválido para " + tipo);
    }

    private Recibo ler(Message mensagem, String tipo) {
        try {
            var raiz = json.readTree(mensagem.getBody());
            if (raiz == null || !raiz.isObject()) throw new IllegalArgumentException("Esperado um objeto JSON");
            var legado = raiz.has("pedidoId") && !raiz.has("version") && !raiz.has("payload") && !raiz.has("messageId");
            var evento = json.treeToValue(legado ? raiz : raiz.required("payload"), Evento.class);
            if (evento == null || evento.pedidoId() == null || evento.clienteId() == null || evento.clienteId().isBlank())
                throw new IllegalArgumentException("Resultado sem pedido ou comprador");
            if (legado) return new Recibo(Envelope.id(tipo, evento.pedidoId()), evento);
            var payload = raiz.required("payload");
            if (!payload.required("clienteId").isString() || evento.clienteId().length() > 255
                    || (tipo.startsWith("PAYMENT.") && !payload.required("totalCentavos").isIntegralNumber())
                    || ("RECUSADA".equals(evento.status()) && !payload.required("produtoIndisponivel").isString()))
                throw new IllegalArgumentException("Campos inválidos no resultado");
            if (!raiz.required("version").isIntegralNumber() || raiz.get("version").asInt() != 1
                    || !tipo.equals(raiz.required("type").asString())
                    || !evento.pedidoId().toString().equals(raiz.required("correlationId").asString()))
                throw new IllegalArgumentException("Envelope incompatível com a entrega");
            Instant.parse(raiz.required("occurredAt").asString());
            return new Recibo(UUID.fromString(raiz.required("messageId").asString()), evento);
        } catch (JacksonException | IllegalArgumentException | java.time.DateTimeException e) {
            throw new IllegalArgumentException("Resultado de pedido inválido", e);
        }
    }

    private void registrar(Recibo recibo) {
        var evento = recibo.evento();
        var chaves = List.of(chaveResultado(evento.pedidoId(), evento.clienteId()), "pedidos:recibo:" + recibo.messageId());
        if (redis.execute(REGISTRAR, chaves, json.writeValueAsString(evento)) == 0) {
            throw new IllegalArgumentException("Resultado conflitante para " + evento.pedidoId());
        }
    }

    private static String chaveResultado(UUID id, String cliente) {
        return "pedidos:resultado:" + id + ":" + cliente;
    }

    Pedido atualizar(String cliente, Pedido pedido) {
        String valor = redis.opsForValue().get(chaveResultado(pedido.id(), cliente));
        if (valor == null) return pedido;
        var evento = json.readValue(valor, Evento.class);
        if ("RECUSADA".equals(evento.status())) {
            if (pedido.itens().stream().noneMatch(i -> i.produtoId().equals(evento.produtoIndisponivel()))) return pedido;
            return new Pedido(pedido.id(), pedido.criadoEm(), "RECUSADA_POR_ESTOQUE", pedido.totalCentavos(),
                    pedido.itens(), evento.produtoIndisponivel());
        }
        if (evento.totalCentavos() != pedido.totalCentavos()) return pedido;
        String status = switch (evento.status()) {
            case "FALHOU" -> "PAGAMENTO_RECUSADO";
            case "EXPIRADO" -> "PAGAMENTO_EXPIRADO";
            case "CONFIRMADO" -> "EM_SEPARACAO";
            default -> throw new IllegalStateException("Resultado de pagamento desconhecido");
        };
        return new Pedido(pedido.id(), pedido.criadoEm(), status, pedido.totalCentavos(), pedido.itens(), null);
    }
}
