package soaresmaybe.dev.pedidos;

import org.springframework.dao.DataAccessException;
import java.net.URI;
import java.time.Instant;
import java.time.temporal.ChronoUnit;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.List;
import java.util.Map;
import java.util.TreeMap;
import java.util.UUID;
import soaresmaybe.dev.pedidos.OutboxPedidos.Registro;
import org.springframework.http.HttpStatus;
import org.springframework.http.ResponseEntity;
import org.springframework.security.core.Authentication;
import org.springframework.security.oauth2.server.resource.authentication.JwtAuthenticationToken;
import org.springframework.web.bind.annotation.*;
import org.springframework.web.server.ResponseStatusException;

@RestController
@RequestMapping("/pedidos")
class PedidosController {
    record Linha(String produtoId, Integer quantidade) {}
    record Compra(List<Linha> itens) {}

    private final Catalogo catalogo;
    private final OutboxPedidos pedidos;
    private final ResultadosPedido resultados;

    PedidosController(Catalogo catalogo, OutboxPedidos pedidos, ResultadosPedido resultados) {
        this.catalogo = catalogo;
        this.pedidos = pedidos;
        this.resultados = resultados;
    }

    @PostMapping
    ResponseEntity<Pedido> criar(Authentication usuario, @RequestBody Compra compra,
            @RequestHeader(value = "Idempotency-Key", required = false) UUID chave) {
        String cliente = cliente(usuario);
        var quantidades = validar(compra);
        UUID id = chave == null ? UUID.randomUUID() : chave;
        if (chave != null) {
            var anterior = pedidos.buscar(id);
            if (anterior != null) return repetido(anterior, cliente, quantidades);
        }

        var produtos = catalogo.disponiveis();
        var itens = new ArrayList<Pedido.Item>();
        long total = 0;
        for (var linha : quantidades.entrySet()) {
            var produto = produtos.get(linha.getKey());
            int quantidade = linha.getValue();
            if (produto == null || quantidade > produto.stock()) {
                throw new ResponseStatusException(HttpStatus.CONFLICT, "Estoque insuficiente: " + linha.getKey());
            }
            try {
                total = Math.addExact(total, Math.multiplyExact(produto.price(), (long) quantidade));
            } catch (ArithmeticException e) {
                throw new ResponseStatusException(HttpStatus.BAD_REQUEST, "Valor do pedido excede o limite");
            }
            itens.add(new Pedido.Item(produto.id(), produto.name(), quantidade, produto.price()));
        }
        var pedido = new Pedido(id, Instant.now().truncatedTo(ChronoUnit.MICROS), "CRIADA", total, itens, null);
        var novo = new Registro(cliente, pedido);
        Registro registrado = pedidos.aceitar(novo);
        if (registrado != novo) return repetido(registrado, cliente, quantidades);
        return ResponseEntity.accepted().location(URI.create("/pedidos/" + id)).body(resultados.atualizar(cliente, pedido));
    }

    @GetMapping
    List<Pedido> listar(Authentication usuario) {
        String cliente = cliente(usuario);
        return pedidos.registros(cliente).stream()
                .map(r -> resultados.atualizar(cliente, r.pedido())).sorted(Comparator.comparing(Pedido::criadoEm).reversed()
                        .thenComparing(Pedido::id)).toList();
    }

    @GetMapping("/{id}")
    Pedido buscar(Authentication usuario, @PathVariable UUID id) {
        String cliente = cliente(usuario);
        var registro = pedidos.buscar(id);
        if (registro == null || !registro.cliente().equals(cliente)) {
            throw new ResponseStatusException(HttpStatus.NOT_FOUND);
        }
        return resultados.atualizar(cliente, registro.pedido());
    }

    private static String cliente(Authentication usuario) {
        String sub = usuario.getName();
        if (sub == null || sub.isBlank() || sub.length() > 255
                || (usuario instanceof JwtAuthenticationToken && sub.startsWith("google:"))) {
            throw new ResponseStatusException(HttpStatus.UNAUTHORIZED, "Token sem identificação válida do comprador");
        }
        return sub;
    }

    private static Map<String, Integer> validar(Compra compra) {
        if (compra.itens() == null || compra.itens().isEmpty()) {
            throw new ResponseStatusException(HttpStatus.BAD_REQUEST, "Informe os itens do pedido");
        }
        var quantidades = new TreeMap<String, Integer>();
        for (var item : compra.itens()) {
            if (item == null || item.produtoId() == null || item.produtoId().isBlank() || item.produtoId().length() > 64
                    || item.quantidade() == null || item.quantidade() <= 0) {
                throw new ResponseStatusException(HttpStatus.BAD_REQUEST, "Item inválido");
            }
            if (quantidades.put(item.produtoId(), item.quantidade()) != null) {
                throw new ResponseStatusException(HttpStatus.BAD_REQUEST, "Produto repetido");
            }
        }
        return quantidades;
    }

    private ResponseEntity<Pedido> repetido(Registro registro, String cliente, Map<String, Integer> quantidades) {
        if (!registro.cliente().equals(cliente)) throw chaveEmUso();
        Pedido pedido = registro.pedido();
        if (pedido.itens().size() != quantidades.size() || pedido.itens().stream()
                .anyMatch(i -> !Integer.valueOf(i.quantidade()).equals(quantidades.get(i.produtoId())))) {
            throw chaveEmUso();
        }
        return ResponseEntity.ok().location(URI.create("/pedidos/" + pedido.id())).body(resultados.atualizar(cliente, pedido));
    }

    private static ResponseStatusException chaveEmUso() {
        return new ResponseStatusException(HttpStatus.CONFLICT, "Chave de idempotência já utilizada");
    }

    @ExceptionHandler(DataAccessException.class)
    @ResponseStatus(HttpStatus.SERVICE_UNAVAILABLE)
    void cacheIndisponivel() {}
}
