-- ============================================================================
-- BATERÍA DE PRUEBA MYSQL (Con errores deliberados para demostrar autocorrección)
-- Dominio: Plataforma de E-Commerce (4 tablas con PK/FK, procedimiento y JOINs)
-- Errores intencionales incluidos:
--   1. Error de sintaxis en `pedidos`: falta una coma entre `fecha_pedido` y `total`.
--   2. Error semántico en `detalle_pedidos`: la FK referencia una columna inexistente (`id_prod` en vez de `id`).
--   3. Error semántico en el procedimiento `confirmar_pedido`: actualiza columna inexistente `estatus` en vez de `estado`.
-- ============================================================================

CREATE TABLE `clientes` (
    `id` INT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    `nombre` VARCHAR(100) NOT NULL,
    `email` VARCHAR(120) NOT NULL UNIQUE,
    `ciudad` VARCHAR(80) NOT NULL,
    `fecha_registro` DATETIME DEFAULT CURRENT_TIMESTAMP
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE `productos` (
    `id` INT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    `sku` VARCHAR(40) NOT NULL UNIQUE,
    `nombre` VARCHAR(120) NOT NULL,
    `categoria` VARCHAR(60) NOT NULL,
    `precio` DECIMAL(10, 2) NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE `pedidos` (
    `id` INT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    `cliente_id` INT UNSIGNED NOT NULL,
    `fecha_pedido` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
    -- ERROR DELIBERADO 1: falta coma al final de la línea anterior
    `total` DECIMAL(10, 2) NOT NULL,
    `estado` VARCHAR(30) NOT NULL DEFAULT 'PENDIENTE',
    CONSTRAINT `fk_pedidos_cliente`
        FOREIGN KEY (`cliente_id`) REFERENCES `clientes`(`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE `detalle_pedidos` (
    `id` INT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    `pedido_id` INT UNSIGNED NOT NULL,
    `producto_id` INT UNSIGNED NOT NULL,
    `cantidad` INT UNSIGNED NOT NULL,
    `precio_unitario` DECIMAL(10, 2) NOT NULL,
    CONSTRAINT `fk_detalle_pedido`
        FOREIGN KEY (`pedido_id`) REFERENCES `pedidos`(`id`),
    CONSTRAINT `fk_detalle_producto`
        -- ERROR DELIBERADO 2: columna referenciada inexistente (`id_prod` en lugar de `id`)
        FOREIGN KEY (`producto_id`) REFERENCES `productos`(`id_prod`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

DELIMITER //
CREATE PROCEDURE `confirmar_pedido`(IN p_pedido_id INT UNSIGNED)
BEGIN
    -- ERROR DELIBERADO 3: la columna correcta es `estado`, no `estatus`
    UPDATE `pedidos`
    SET `estatus` = 'CONFIRMADO'
    WHERE `id` = p_pedido_id;
END //
DELIMITER ;

CALL `confirmar_pedido`(1);

-- Consulta 1: Pedidos con información del cliente y estado actualizado
SELECT c.`nombre` AS cliente, c.`ciudad`, p.`id` AS pedido_id, p.`total`, p.`estado`
FROM `pedidos` p
JOIN `clientes` c ON c.`id` = p.`cliente_id`
ORDER BY p.`id`;

-- Consulta 2: Detalle completo de productos comprados por cliente (N:M)
SELECT c.`nombre` AS cliente, pr.`nombre` AS producto, pr.`categoria`, d.`cantidad`, d.`precio_unitario`
FROM `detalle_pedidos` d
JOIN `pedidos` p ON p.`id` = d.`pedido_id`
JOIN `clientes` c ON c.`id` = p.`cliente_id`
JOIN `productos` pr ON pr.`id` = d.`producto_id`
ORDER BY p.`id`, d.`id`;
