USE loja;

CREATE TABLE IF NOT EXISTS reserva_estoque (
    pedido_id CHAR(36) PRIMARY KEY,
    cliente_id VARCHAR(255) NOT NULL,
    itens LONGTEXT NOT NULL,
    status ENUM('PENDENTE','RESERVADA','RECUSADA','EFETIVADA','COMPENSADA') NOT NULL,
    produto_indisponivel VARCHAR(64) NULL
) ENGINE=InnoDB DEFAULT CHARACTER SET utf8mb4;

CREATE TABLE IF NOT EXISTS estoque_evento (
    message_id CHAR(36) PRIMARY KEY,
    tipo VARCHAR(40) NOT NULL,
    pedido_id CHAR(36) NOT NULL,
    payload LONGTEXT NOT NULL,
    saida LONGTEXT NULL,
    INDEX por_pedido (pedido_id, tipo)
) ENGINE=InnoDB DEFAULT CHARACTER SET utf8mb4;
