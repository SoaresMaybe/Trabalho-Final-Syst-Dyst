package soaresmaybe.dev.pedidos;

import java.io.IOException;
import java.util.concurrent.ExecutionException;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.TimeoutException;
import org.springframework.amqp.core.Message;
import org.springframework.amqp.rabbit.connection.CorrelationData;
import org.springframework.amqp.rabbit.core.RabbitTemplate;

final class EnvioConfirmado {
    private EnvioConfirmado() {}

    static void enviar(RabbitTemplate rabbit, String exchange, String rota, Message mensagem)
            throws InterruptedException, ExecutionException, TimeoutException, IOException {
        var confirmacao = new CorrelationData();
        rabbit.send(exchange, rota, mensagem, confirmacao);
        if (!confirmacao.getFuture().get(5, TimeUnit.SECONDS).ack() || confirmacao.getReturned() != null)
            throw new IOException("Publicação não confirmada ou sem rota no RabbitMQ");
    }
}
