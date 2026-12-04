using System.Security.Cryptography;
using System.Text;
using System.Text.Json;

namespace Estoque;

internal sealed record Envelope(Guid MessageId, Guid CorrelationId, string Type, int Version,
    DateTimeOffset OccurredAt, JsonElement Payload)
{
    internal static Guid Id(string tipo, Guid pedido)
    {
        var bytes = MD5.HashData(Encoding.UTF8.GetBytes($"{tipo}:{pedido:D}"));
        bytes[6] = (byte)((bytes[6] & 15) | 48);
        bytes[8] = (byte)((bytes[8] & 63) | 128);
        return new Guid(bytes, bigEndian: true);
    }

    internal static Envelope Ler(ReadOnlySpan<byte> corpo, string tipo)
    {
        var raiz = JsonSerializer.Deserialize<JsonElement>(corpo);
        if (raiz.ValueKind != JsonValueKind.Object) throw new InvalidDataException("Evento inválido.");
        if (raiz.TryGetProperty("pedidoId", out var legado) && !raiz.TryGetProperty("payload", out _)
            && !raiz.TryGetProperty("messageId", out _) && !raiz.TryGetProperty("version", out _)
            && legado.ValueKind == JsonValueKind.String && legado.TryGetGuid(out var id))
            return new(Id(tipo, id), id, tipo, 1, DateTimeOffset.UnixEpoch, raiz);
        var e = raiz.Deserialize<Envelope>(Compra.Json);
        if (e is null || e.Type != tipo || e.Version != 1 || e.OccurredAt == default || e.MessageId == Guid.Empty
            || e.Payload.ValueKind != JsonValueKind.Object || !e.Payload.TryGetProperty("pedidoId", out var pedido)
            || pedido.ValueKind != JsonValueKind.String || !pedido.TryGetGuid(out var correlacao)
            || correlacao == Guid.Empty || e.CorrelationId != correlacao)
            throw new InvalidDataException("Envelope incompatível com a entrega.");
        if (!Texto(e.Payload, "clienteId", 255) || !Inteiro(e.Payload, "totalCentavos", 0))
            throw new InvalidDataException("Comprador ou valor inválido.");
        if (tipo == "ORDER.PAYMENT")
        {
            if (!e.Payload.TryGetProperty("itens", out var itens) || itens.ValueKind != JsonValueKind.Array
                || itens.GetArrayLength() == 0)
                throw new InvalidDataException("Pedido sem itens.");
            foreach (var item in itens.EnumerateArray())
                if (item.ValueKind != JsonValueKind.Object || !Texto(item, "titulo", int.MaxValue)
                    || !Inteiro(item, "quantidade", 1) || !Inteiro(item, "valorUnitarioCentavos", 0))
                    throw new InvalidDataException("Item sem título, quantidade ou valor válido.");
        }
        return e;
    }

    private static bool Texto(JsonElement obj, string campo, int maximo) =>
        obj.TryGetProperty(campo, out var valor) && valor.ValueKind == JsonValueKind.String
        && valor.GetString() is string texto && !string.IsNullOrWhiteSpace(texto) && texto.Length <= maximo;

    private static bool Inteiro(JsonElement obj, string campo, long minimo) =>
        obj.TryGetProperty(campo, out var valor) && valor.ValueKind == JsonValueKind.Number
        && valor.TryGetInt64(out var numero) && numero >= minimo;
}
