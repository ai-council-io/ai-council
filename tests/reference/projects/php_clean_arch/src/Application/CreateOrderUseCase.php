<?php

declare(strict_types=1);

namespace Bookshop\Application;

use Bookshop\Domain\Model\Order;
use Bookshop\Domain\Port\UserRepositoryInterface;
use Bookshop\Domain\Port\BookRepositoryInterface;
use Bookshop\Domain\Port\OrderRepositoryInterface;

class CreateOrderUseCase
{
    public function __construct(
        private readonly UserRepositoryInterface $userRepo,
        private readonly BookRepositoryInterface $bookRepo,
        private readonly OrderRepositoryInterface $orderRepo,
    ) {}

    /** @param int[] $bookIds */
    public function execute(int $userId, array $bookIds): Order
    {
        $user = $this->userRepo->findById($userId);
        if ($user === null) {
            throw new \RuntimeException("User not found: {$userId}");
        }

        $order = new Order(id: rand(1, 10000), user: $user);
        foreach ($bookIds as $bookId) {
            $book = $this->bookRepo->findById($bookId);
            if ($book !== null) {
                $order->addItem($book);
            }
        }

        $this->orderRepo->save($order);
        return $order;
    }
}
