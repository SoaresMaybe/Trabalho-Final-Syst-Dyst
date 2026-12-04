package soaresmaybe.dev.pedidos;

import java.util.Collection;
import java.util.List;
import java.util.UUID;
import org.springframework.data.redis.core.StringRedisTemplate;
import org.springframework.data.redis.core.script.DefaultRedisScript;
import org.springframework.stereotype.Component;
import tools.jackson.databind.ObjectMapper;

@Component
class OutboxPedidos {
    record Registro(String cliente, Pedido pedido) {}
    private static final String REGISTROS = "pedidos:registros";
    private static final String PENDENTES = "pedidos:pendentes";

    private static final DefaultRedisScript<String> ACEITAR = new DefaultRedisScript<>("""
            local anterior = redis.call('HGET', KEYS[1], ARGV[1])
            if anterior then return anterior end
            redis.call('HSET', KEYS[1], ARGV[1], ARGV[2])
            redis.call('SADD', KEYS[2], ARGV[1])
            redis.call('ZADD', KEYS[3], redis.call('TIME')[1], ARGV[1])
            return nil
            """, String.class);

    private static final DefaultRedisScript<String> PROXIMO = new DefaultRedisScript<>("""
            local agora = tonumber(redis.call('TIME')[1])
            local ids = redis.call('ZRANGEBYSCORE', KEYS[1], '-inf', agora, 'LIMIT', 0, 1)
            if #ids == 0 then return nil end
            redis.call('ZADD', KEYS[1], agora + 10, ids[1])
            return redis.call('HGET', KEYS[2], ids[1])
            """, String.class);

    private final ObjectMapper json;
    private final StringRedisTemplate redis;

    OutboxPedidos(ObjectMapper json, StringRedisTemplate redis) {
        this.json = json;
        this.redis = redis;
    }

    Registro buscar(UUID id) {
        String valor = redis.<String, String>opsForHash().get(REGISTROS, id.toString());
        return valor == null ? null : json.readValue(valor, Registro.class);
    }

    Collection<Registro> registros(String cliente) {
        var ids = redis.opsForSet().members("pedidos:cliente:" + cliente);
        if (ids.isEmpty()) return List.of();
        return redis.<String, String>opsForHash().multiGet(REGISTROS, ids).stream()
                .map(valor -> json.readValue(valor, Registro.class)).toList();
    }

    Registro aceitar(Registro novo) {
        String anterior = redis.execute(ACEITAR, List.of(REGISTROS, "pedidos:cliente:" + novo.cliente(), PENDENTES),
                novo.pedido().id().toString(), json.writeValueAsString(novo));
        return anterior == null ? novo : json.readValue(anterior, Registro.class);
    }

    Registro proximo() {
        String valor = redis.execute(PROXIMO, List.of(PENDENTES, REGISTROS));
        return valor == null ? null : json.readValue(valor, Registro.class);
    }

    void confirmar(Registro registro) {
        redis.opsForZSet().remove(PENDENTES, registro.pedido().id().toString());
    }
}
