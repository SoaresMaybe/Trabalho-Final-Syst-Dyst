using System.Text.Json;
using RabbitMQ.Client;
using RabbitMQ.Client.Events;

namespace Estoque;

internal static class Consumidor
{
    private static string Config(string nome, string padrao) => Environment.GetEnvironmentVariable(nome) ?? padrao;
    private static readonly string Entrada = Config("FILA_ESTOQUE_RESERVAR", "estoque.reservar");
    private static readonly string Resultados = Config("EXCHANGE_RESERVA", "ESTOQUE.RESERVA.RESULTADO");
    private static readonly string Confirmacoes = Config("FILA_ESTOQUE_CONFIRMADO", "estoque.pagamento-confirmado");
    private static readonly string Falhas = Config("FILA_ESTOQUE_FALHOU", "estoque.pagamento-falhou");

    internal static async Task ExecutarAsync(ConnectionFactory broker, ReservasMySql reservas, CacheSaldos cache,
        Action<Func<bool>> aoConsumir, CancellationToken ct)
    {
        await using var conexao = await broker.CreateConnectionAsync(ct);
        await using var canal = await conexao.CreateChannelAsync(cancellationToken: ct);
        var confirms = new CreateChannelOptions(publisherConfirmationsEnabled: true, publisherConfirmationTrackingEnabled: true);
        await using var publicador = await conexao.CreateChannelAsync(confirms, ct);
        await canal.BasicQosAsync(0, 1, false, ct);

        var encerrado = new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);
        var consumidor = new AsyncEventingBasicConsumer(canal);
        consumidor.UnregisteredAsync += (_, _) => { encerrado.TrySetResult(); return Task.CompletedTask; };
        canal.ChannelShutdownAsync += (_, _) => { encerrado.TrySetResult(); return Task.CompletedTask; };
        consumidor.ReceivedAsync += async (_, entrega) =>
        {
            try
            {
                var tipo = entrega.ConsumerTag == Confirmacoes ? "PAYMENT.CONFIRMED"
                    : entrega.ConsumerTag == Falhas ? "PAYMENT.FAILED" : "ORDER.PAYMENT";
                var evento = Envelope.Ler(entrega.Body.Span, tipo);
                var saida = await reservas.ProcessarAsync(evento, ct);
                if (entrega.Redelivered) Console.WriteLine($"Reentrega de {tipo} {evento.MessageId}.");
                if (saida == null || saida.Payload.GetProperty("status").GetString() == "RESERVADA")
                    await cache.AtualizarAsync(ct);
                if (saida != null) await PublicarAsync(saida);
                await canal.BasicAckAsync(entrega.DeliveryTag, false, ct);
                if (saida != null)
                    Console.WriteLine($"Reserva processada replica={Environment.MachineName} pedido={evento.CorrelationId} status={saida.Payload.GetProperty("status").GetString()}");
            }
            catch (Exception e) when (e is JsonException or InvalidDataException)
            {
                try
                {
                    Console.Error.WriteLine($"Falha de consumo fila={entrega.ConsumerTag} id={entrega.BasicProperties.MessageId} pedido={entrega.BasicProperties.CorrelationId}: {e.Message}");
                    await canal.BasicRejectAsync(entrega.DeliveryTag, requeue: true, cancellationToken: ct);
                }
                catch (Exception falha) { encerrado.TrySetException(falha); }
            }
            catch (Exception e)
            {
                Console.Error.WriteLine($"Falha de consumo fila={entrega.ConsumerTag} id={entrega.BasicProperties.MessageId} pedido={entrega.BasicProperties.CorrelationId}: {e.Message}");
                encerrado.TrySetException(e);
            }
        };
        async Task PublicarAsync(Envelope saida)
        {
            var props = new BasicProperties
            {
                Type = saida.Type,
                ContentType = "application/json",
                Persistent = true,
                MessageId = saida.MessageId.ToString("D"),
                CorrelationId = saida.CorrelationId.ToString("D")
            };
            using var prazo = CancellationTokenSource.CreateLinkedTokenSource(ct);
            prazo.CancelAfter(TimeSpan.FromSeconds(10));
            await publicador.BasicPublishAsync(Resultados, saida.Payload.GetProperty("status").GetString()!,
                mandatory: true, basicProperties: props, body: JsonSerializer.SerializeToUtf8Bytes(saida, Compra.Json),
                cancellationToken: prazo.Token);
        }
        await canal.BasicConsumeAsync(Entrada, autoAck: false, consumerTag: Entrada, noLocal: false,
            exclusive: false, arguments: null, consumer: consumidor, cancellationToken: ct);
        await canal.BasicConsumeAsync(Confirmacoes, autoAck: false, consumerTag: Confirmacoes, noLocal: false,
            exclusive: false, arguments: null, consumer: consumidor, cancellationToken: ct);
        await canal.BasicConsumeAsync(Falhas, autoAck: false, consumerTag: Falhas, noLocal: false,
            exclusive: false, arguments: null, consumer: consumidor, cancellationToken: ct);
        Console.WriteLine($"Consumindo {Entrada}, {Confirmacoes} e {Falhas}.");
        aoConsumir(() => conexao.IsOpen && canal.IsOpen && publicador.IsOpen && !encerrado.Task.IsCompleted);
        while (await Task.WhenAny(encerrado.Task, Task.Delay(TimeSpan.FromSeconds(5), ct)) != encerrado.Task)
        {
            ct.ThrowIfCancellationRequested();
            await cache.PreencherSeAusenteAsync(ct);
        }
        await encerrado.Task;
        ct.ThrowIfCancellationRequested();
        throw new IOException("O RabbitMQ encerrou o consumidor.");
    }
}
