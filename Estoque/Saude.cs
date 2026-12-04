using MySqlConnector;
using StackExchange.Redis;

namespace Estoque;

internal sealed record Saude(string Banco, IConnectionMultiplexer Redis, Func<bool> Consumindo)
{
    internal async Task<bool> VerificarAsync(CancellationToken ct)
    {
        if (!Consumindo() || !Redis.IsConnected) return false;
        await Redis.GetDatabase().PingAsync().WaitAsync(ct);
        await using var conexao = new MySqlConnection(Banco);
        await conexao.OpenAsync(ct);
        return await conexao.PingAsync(ct);
    }
}
