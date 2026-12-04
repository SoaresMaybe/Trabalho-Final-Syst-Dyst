package soaresmaybe.dev.pedidos;

import com.fasterxml.jackson.annotation.JsonInclude;
import java.time.Instant;
import java.util.List;
import java.util.UUID;

record Pedido(UUID id, Instant criadoEm, String status, long totalCentavos, List<Item> itens,
        @JsonInclude(JsonInclude.Include.NON_NULL) String produtoIndisponivel) {
    record Item(String produtoId, String titulo, int quantidade, long valorUnitarioCentavos) {}
}
