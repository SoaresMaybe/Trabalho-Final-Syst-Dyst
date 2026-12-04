package soaresmaybe.dev.pedidos;

import java.nio.charset.StandardCharsets;
import java.time.Instant;
import java.util.UUID;

record Envelope<T>(UUID messageId, UUID correlationId, String type, int version, Instant occurredAt, T payload) {
    static UUID id(String tipo, UUID pedido) {
        return UUID.nameUUIDFromBytes((tipo + ":" + pedido).getBytes(StandardCharsets.UTF_8));
    }
}
