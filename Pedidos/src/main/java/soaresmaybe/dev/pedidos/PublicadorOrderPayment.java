package soaresmaybe.dev.pedidos;

import java.io.IOException;
import java.util.Map;
import java.util.concurrent.ExecutionException;
import java.util.concurrent.TimeoutException;
import org.springframework.amqp.AmqpException;
import org.springframework.amqp.core.MessageBuilder;
import org.springframework.amqp.rabbit.core.RabbitTemplate;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.amqp.core.MessageDeliveryMode;
import org.springframework.context.annotation.Configuration;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.scheduling.annotation.EnableScheduling;
import org.springframework.scheduling.annotation.Scheduled;
import tools.jackson.databind.ObjectMapper;

@Configuration(proxyBeanMethods = false)
@EnableScheduling
class PublicadorOrderPayment {
    private static final Logger log = LoggerFactory.getLogger(PublicadorOrderPayment.class);
    private static final String TIPO = "ORDER.PAYMENT";
    private final String exchangePedido;
    private final RabbitTemplate rabbit;
    private final ObjectMapper json;

    private final OutboxPedidos outbox;

    PublicadorOrderPayment(RabbitTemplate rabbit, ObjectMapper json, OutboxPedidos outbox,
                           @Value("${EXCHANGE_PEDIDO:ORDER.PAYMENT}") String exchangePedido) {
        this.exchangePedido = exchangePedido;
        this.rabbit = rabbit;
        this.json = json;
        this.outbox = outbox;
    }

    @Scheduled(fixedDelayString = "${pedidos.outbox.intervalo-ms:1000}", initialDelayString = "${pedidos.outbox.inicio-ms:1000}")
    void escoar() {
        for (var registro = outbox.proximo(); registro != null; registro = outbox.proximo()) {
            try {
                publicar(registro.pedido(), registro.cliente());
                outbox.confirmar(registro);
            } catch (InterruptedException e) {
                Thread.currentThread().interrupt();
                return;
            } catch (AmqpException | IOException | ExecutionException | TimeoutException e) {
                log.warn("Publicação pendente para {}: {}", registro.pedido().id(), e.toString());
                return;
            }
        }
    }

    private void publicar(Pedido pedido, String clienteId) throws InterruptedException, ExecutionException, TimeoutException, IOException {
        String id = pedido.id().toString();
        var messageId = Envelope.id(TIPO, pedido.id());
        var payload = Map.of("pedidoId", id, "clienteId", clienteId,
                "itens", pedido.itens(), "totalCentavos", pedido.totalCentavos());
        var corpo = json.writeValueAsBytes(new Envelope<>(messageId, pedido.id(), TIPO, 1, pedido.criadoEm(), payload));
        var mensagem = MessageBuilder.withBody(corpo).setContentType("application/json")
                .setDeliveryMode(MessageDeliveryMode.PERSISTENT).setType(TIPO).setMessageId(messageId.toString()).setCorrelationId(id).build();
        EnvioConfirmado.enviar(rabbit, exchangePedido, "", mensagem);
    }
}
