using System.Text.Json;
using StackExchange.Redis;

namespace Estoque;

internal sealed class CacheSaldos(IDatabase redis, ReservasMySql reservas)
{
    private const string Chave = "estoque:saldos:v1";

    internal async Task PreencherSeAusenteAsync(CancellationToken ct)
    {
        if (!await redis.KeyExistsAsync(Chave))
            await AtualizarAsync(ct);
    }

    internal async Task AtualizarAsync(CancellationToken ct)
    {
        while (true)
        {
            ct.ThrowIfCancellationRequested();
            var anterior = await redis.StringGetAsync(Chave);
            var saldos = await reservas.LerSaldosAsync(ct);
            var snapshot = JsonSerializer.Serialize(new { revisao = Guid.NewGuid(), saldos });

            var transacao = redis.CreateTransaction();
            transacao.AddCondition(anterior.IsNull
                ? Condition.KeyNotExists(Chave)
                : Condition.StringEqual(Chave, anterior));
            var gravacao = transacao.StringSetAsync(Chave, snapshot);
            if (await transacao.ExecuteAsync())
            {
                await gravacao;
                return;
            }
        }
    }
}
