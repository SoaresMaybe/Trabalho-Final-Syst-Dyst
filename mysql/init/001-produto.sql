USE loja;

CREATE TABLE IF NOT EXISTS produto (
    ID VARCHAR(64) PRIMARY KEY,
    titulo VARCHAR(255) NOT NULL,
    descricao TEXT NOT NULL,
    valor INT UNSIGNED NOT NULL COMMENT 'Preço em centavos',
    qnt_estoque INT UNSIGNED NOT NULL DEFAULT 0,
    categoria ENUM('Cadernos', 'Planners', 'Blocos') NOT NULL
) DEFAULT CHARACTER SET utf8mb4;
