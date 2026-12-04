using System.Data;
using System.Text.Json;
using MySqlConnector;

namespace Estoque;

internal sealed class ReservasMySql(string conexao)
{
    internal async Task<Dictionary<string, long>> LerSaldosAsync(CancellationToken ct)
    {
        await using var db = new MySqlConnection(conexao);
        await db.OpenAsync(ct);
        await using var cmd = new MySqlCommand("SELECT ID, qnt_estoque FROM produto", db);
        await using var linhas = await cmd.ExecuteReaderAsync(ct);
        var saldos = new Dictionary<string, long>(StringComparer.Ordinal);
        while (await linhas.ReadAsync(ct))
            saldos.Add(linhas.GetString(0), linhas.GetUInt32(1));
        return saldos;
    }

    internal async Task<Envelope?> ProcessarAsync(Envelope evento, CancellationToken ct)
    {
        await using var db = new MySqlConnection(conexao);
        await db.OpenAsync(ct);
        await using var tx = await db.BeginTransactionAsync(IsolationLevel.ReadCommitted, ct);
        await using var inserir = new MySqlCommand("""
            INSERT INTO estoque_evento (message_id, tipo, pedido_id, payload)
            VALUES (@id, @tipo, @pedido, @payload)
            """, db, tx);
        inserir.Parameters.AddWithValue("@id", evento.MessageId.ToString("D"));
        inserir.Parameters.AddWithValue("@tipo", evento.Type);
        inserir.Parameters.AddWithValue("@pedido", evento.CorrelationId.ToString("D"));
        inserir.Parameters.AddWithValue("@payload", evento.Payload.GetRawText());
        try { await inserir.ExecuteNonQueryAsync(ct); }
        catch (MySqlException e) when (e.Number == 1062)
        {
            await using var ler = new MySqlCommand("SELECT tipo, payload, saida FROM estoque_evento WHERE message_id=@id", db, tx);
            ler.Parameters.AddWithValue("@id", evento.MessageId.ToString("D"));
            await using var linha = await ler.ExecuteReaderAsync(ct);
            await linha.ReadAsync(ct);
            if (linha.GetString(0) != evento.Type || !JsonElement.DeepEquals(
                    JsonSerializer.Deserialize<JsonElement>(linha.GetString(1)), evento.Payload))
                throw new InvalidDataException("messageId reutilizado com outro conteúdo.");
            return linha.IsDBNull(2) ? null : JsonSerializer.Deserialize<Envelope>(linha.GetString(2), Compra.Json);
        }

        Envelope? saida = null;
        if (evento.Type == "ORDER.PAYMENT")
        {
            var resultado = await ReservarAsync(db, tx, Compra.Ler(evento.Payload), ct);
            const string tipo = "ESTOQUE.RESERVA.RESULTADO";
            await using var anterior = new MySqlCommand("""
                SELECT saida FROM estoque_evento WHERE pedido_id=@pedido AND tipo='ORDER.PAYMENT' AND saida IS NOT NULL LIMIT 1
                """, db, tx);
            anterior.Parameters.AddWithValue("@pedido", resultado.PedidoId.ToString("D"));
            saida = await anterior.ExecuteScalarAsync(ct) is string gravada
                ? JsonSerializer.Deserialize<Envelope>(gravada, Compra.Json)!
                : new(Envelope.Id(tipo, resultado.PedidoId), resultado.PedidoId, tipo, 1,
                    DateTimeOffset.UtcNow, JsonSerializer.SerializeToElement(resultado, Compra.Json));
            await using var gravar = new MySqlCommand("UPDATE estoque_evento SET saida=@saida WHERE message_id=@id", db, tx);
            gravar.Parameters.AddWithValue("@saida", JsonSerializer.Serialize(saida, Compra.Json));
            gravar.Parameters.AddWithValue("@id", evento.MessageId.ToString("D"));
            await gravar.ExecuteNonQueryAsync(ct);
        }
        else
        {
            var pagamento = evento.Payload.Deserialize<Pagamento>(Compra.Json);
            if (pagamento == null || string.IsNullOrWhiteSpace(pagamento.ClienteId))
                throw new InvalidDataException("Pagamento sem comprador.");
            if (evento.Type == "PAYMENT.FAILED" && pagamento.Status is ("FALHOU" or "EXPIRADO"))
                await CompensarAsync(db, tx, pagamento.PedidoId, pagamento.ClienteId, ct);
            else if (evento.Type == "PAYMENT.CONFIRMED" && pagamento.Status == "CONFIRMADO")
                await EfetivarAsync(db, tx, pagamento.PedidoId, pagamento.ClienteId, ct);
            else throw new InvalidDataException("Status incompatível com a fila de pagamento.");
        }
        await tx.CommitAsync(ct);
        return saida;
    }

    private sealed record Pagamento(Guid PedidoId, string ClienteId, string Status);

    private static async Task EfetivarAsync(MySqlConnection db, MySqlTransaction tx, Guid pedido, string cliente, CancellationToken ct)
    {
        await using var cmd = new MySqlCommand("""
            UPDATE reserva_estoque SET status = 'EFETIVADA'
            WHERE pedido_id = @id AND BINARY cliente_id = BINARY @cliente AND status IN ('RESERVADA', 'EFETIVADA')
            """, db, tx);
        cmd.Parameters.AddWithValue("@id", pedido.ToString("D"));
        cmd.Parameters.AddWithValue("@cliente", cliente);
        if (await cmd.ExecuteNonQueryAsync(ct) != 1)
            throw new InvalidDataException($"Pedido {pedido} sem reserva aprovada para esse comprador.");
    }

    private static async Task<Resultado> ReservarAsync(MySqlConnection db, MySqlTransaction tx, Compra compra, CancellationToken ct)
    {
        var id = compra.PedidoId.ToString("D");
        var itens = JsonSerializer.Serialize(compra.Itens, Compra.Json);
        await using var registrar = new MySqlCommand("""
            INSERT INTO reserva_estoque (pedido_id, cliente_id, itens, status)
            VALUES (@id, @cliente, @itens, 'PENDENTE')
            ON DUPLICATE KEY UPDATE pedido_id = reserva_estoque.pedido_id
            """, db, tx);
        registrar.Parameters.AddWithValue("@id", id);
        registrar.Parameters.AddWithValue("@cliente", compra.ClienteId);
        registrar.Parameters.AddWithValue("@itens", itens);
        await registrar.ExecuteNonQueryAsync(ct);

        await using var consultar = new MySqlCommand("""
            SELECT cliente_id, itens, status, produto_indisponivel FROM reserva_estoque WHERE pedido_id = @id
            """, db, tx);
        consultar.Parameters.AddWithValue("@id", id);
        Resultado resultado;
        await using (var linha = await consultar.ExecuteReaderAsync(ct))
        {
            await linha.ReadAsync(ct);
            if (linha.GetString(0) != compra.ClienteId || linha.GetString(1) != itens)
                throw new InvalidDataException($"O pedido {id} já foi recebido com outro conteúdo.");
            resultado = new(compra.PedidoId, compra.ClienteId, linha.GetString(2), linha.IsDBNull(3) ? null : linha.GetString(3));
        }

        if (resultado.Status == "PENDENTE")
        {
            await tx.SaveAsync("antes_dos_itens", ct);
            resultado = new(compra.PedidoId, compra.ClienteId, "RESERVADA", null);
            foreach (var item in compra.Itens)
            {
                await using var baixar = new MySqlCommand("""
                    UPDATE produto SET qnt_estoque = qnt_estoque - @qtd
                    WHERE ID = @produto AND BINARY ID = BINARY @produto AND qnt_estoque >= @qtd
                    """, db, tx);
                baixar.Parameters.AddWithValue("@produto", item.ProdutoId);
                baixar.Parameters.AddWithValue("@qtd", item.Quantidade);
                if (await baixar.ExecuteNonQueryAsync(ct) == 1) continue;

                await tx.RollbackAsync("antes_dos_itens", ct);
                resultado = new(compra.PedidoId, compra.ClienteId, "RECUSADA", item.ProdutoId);
                break;
            }
            await using var finalizar = new MySqlCommand("""
                UPDATE reserva_estoque SET status = @status, produto_indisponivel = @produto WHERE pedido_id = @id
                """, db, tx);
            finalizar.Parameters.AddWithValue("@id", id);
            finalizar.Parameters.AddWithValue("@status", resultado.Status);
            finalizar.Parameters.AddWithValue("@produto", (object?)resultado.ProdutoIndisponivel ?? DBNull.Value);
            await finalizar.ExecuteNonQueryAsync(ct);
        }
        return resultado.Status is "EFETIVADA" or "COMPENSADA" ? resultado with { Status = "RESERVADA" } : resultado;
    }

    private static async Task CompensarAsync(MySqlConnection db, MySqlTransaction tx, Guid pedido, string cliente, CancellationToken ct)
    {
        await using var consultar = new MySqlCommand("""
            SELECT status, itens FROM reserva_estoque
            WHERE pedido_id = @id AND BINARY cliente_id = BINARY @cliente FOR UPDATE
            """, db, tx);
        consultar.Parameters.AddWithValue("@id", pedido.ToString("D"));
        consultar.Parameters.AddWithValue("@cliente", cliente);
        Item[] itens;
        await using (var linha = await consultar.ExecuteReaderAsync(ct))
        {
            if (!await linha.ReadAsync(ct)) throw new InvalidDataException($"Reserva desconhecida para {pedido}.");
            var status = linha.GetString(0);
            if (status == "COMPENSADA") return;
            if (status != "RESERVADA") throw new InvalidDataException($"Reserva {pedido} em estado {status}.");
            itens = JsonSerializer.Deserialize<Item[]>(linha.GetString(1), Compra.Json)!;
        }
        foreach (var item in itens)
        {
            await using var devolver = new MySqlCommand("""
                UPDATE produto SET qnt_estoque = qnt_estoque + @qtd WHERE ID = @produto
                """, db, tx);
            devolver.Parameters.AddWithValue("@produto", item.ProdutoId);
            devolver.Parameters.AddWithValue("@qtd", item.Quantidade);
            if (await devolver.ExecuteNonQueryAsync(ct) != 1)
                throw new InvalidOperationException($"Produto {item.ProdutoId} ausente ao compensar {pedido}.");
        }
        await using var finalizar = new MySqlCommand("UPDATE reserva_estoque SET status='COMPENSADA' WHERE pedido_id=@id", db, tx);
        finalizar.Parameters.AddWithValue("@id", pedido.ToString("D"));
        await finalizar.ExecuteNonQueryAsync(ct);
    }
}
