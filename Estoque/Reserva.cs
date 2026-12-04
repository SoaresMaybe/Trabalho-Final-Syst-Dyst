using System.Text.Json;

namespace Estoque;

internal sealed record Item(string ProdutoId, int Quantidade);
internal sealed record Resultado(Guid PedidoId, string ClienteId, string Status, string? ProdutoIndisponivel);
internal sealed record Compra(Guid PedidoId, string ClienteId, Item[] Itens)
{
    internal static readonly JsonSerializerOptions Json = new(JsonSerializerDefaults.Web);

    internal static Compra Ler(JsonElement payload)
    {
        var compra = payload.Deserialize<Compra>(Json);
        if (compra is null || compra.PedidoId == Guid.Empty || string.IsNullOrWhiteSpace(compra.ClienteId)
            || compra.ClienteId.Length > 255 || compra.Itens is not { Length: > 0 })
            throw new InvalidDataException("Pedido sem identificação, comprador ou itens.");

        var ids = new HashSet<string>(StringComparer.Ordinal);
        foreach (var item in compra.Itens)
        {
            if (item is null || string.IsNullOrWhiteSpace(item.ProdutoId) || item.ProdutoId.Length > 64
                || item.Quantidade <= 0 || !ids.Add(item.ProdutoId))
                throw new InvalidDataException($"Item inválido ou repetido no pedido {compra.PedidoId}.");
        }
        Array.Sort(compra.Itens, (a, b) => string.CompareOrdinal(a.ProdutoId, b.ProdutoId));
        return compra;
    }
}
