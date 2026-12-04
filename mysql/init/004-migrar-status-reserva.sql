USE loja;

SET @migracao = (
    SELECT IF(LOCATE('''COMPENSADA''', COLUMN_TYPE) = 0,
        'ALTER TABLE reserva_estoque MODIFY status ENUM(''PENDENTE'',''RESERVADA'',''RECUSADA'',''EFETIVADA'',''COMPENSADA'') NOT NULL',
        'SELECT 1')
    FROM information_schema.COLUMNS
    WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'reserva_estoque' AND COLUMN_NAME = 'status'
);
PREPARE migrar_status FROM @migracao;
EXECUTE migrar_status;
DEALLOCATE PREPARE migrar_status;
