<?php

declare(strict_types=1);

namespace Bookshop\Api;

use Bookshop\Application\CreateOrderUseCase;
use Bookshop\Application\ListBooksUseCase;

class OrderController
{
    public function __construct(
        private readonly CreateOrderUseCase $createOrder,
        private readonly ListBooksUseCase $listBooks,
    ) {}

    /** @param int[] $bookIds */
    public function createOrder(int $userId, array $bookIds): array
    {
        $order = $this->createOrder->execute($userId, $bookIds);
        return ['order_id' => $order->id, 'total' => $order->getTotal()];
    }

    public function listBooks(): array
    {
        return $this->listBooks->execute();
    }
}
