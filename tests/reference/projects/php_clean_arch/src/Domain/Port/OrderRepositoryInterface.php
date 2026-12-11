<?php

declare(strict_types=1);

namespace Bookshop\Domain\Port;

use Bookshop\Domain\Model\Order;

interface OrderRepositoryInterface
{
    public function save(Order $order): void;

    /** @return Order[] */
    public function findByUserId(int $userId): array;
}
