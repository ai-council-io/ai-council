<?php

declare(strict_types=1);

namespace Bookshop\Infrastructure;

use Bookshop\Domain\Model\Order;
use Bookshop\Domain\Port\OrderRepositoryInterface;
use Bookshop\Application\CreateOrderUseCase;

class InMemoryOrderRepository implements OrderRepositoryInterface
{
    /** @var Order[] */
    private array $orders = [];

    public function save(Order $order): void
    {
        $this->orders[] = $order;
    }

    /** @return Order[] */
    public function findByUserId(int $userId): array
    {
        return array_filter(
            $this->orders,
            fn(Order $o) => $o->user->id === $userId,
        );
    }
}
