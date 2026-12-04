USE loja;

INSERT INTO produto (ID, titulo, descricao, valor, qnt_estoque, categoria) VALUES
    ('bosque', 'Caderno Bosque', 'A5 · 96 folhas pautadas', 3900, 8, 'Cadernos'),
    ('solar', 'Planner Solar', 'Sem data · 52 semanas', 5800, 4, 'Planners'),
    ('mare', 'Bloco Maré', 'A6 · 80 folhas lisas', 2400, 12, 'Blocos'),
    ('argila', 'Caderno Argila', 'A5 · 96 folhas pontilhadas', 4200, 5, 'Cadernos'),
    ('lunar', 'Planner Lunar', 'Mensal · 12 meses', 5200, 6, 'Planners'),
    ('lima', 'Bloco Lima', 'A6 · 60 folhas quadriculadas', 2200, 9, 'Blocos')
ON DUPLICATE KEY UPDATE ID = produto.ID;
