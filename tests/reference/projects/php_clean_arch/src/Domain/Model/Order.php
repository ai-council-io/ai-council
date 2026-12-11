<?php

declare(strict_types=1);

namespace Bookshop\Domain\Model;

class Order
{
    /** @var Book[] */
    private array $items = [];

    public function __construct(
        public readonly int $id,
        public readonly User $user,
    ) {}

    public function addItem(Book $book): void
    {
        $this->items[] = $book;
    }

    public function getTotal(): float
    {
        $total = 0.0;
        foreach ($this->items as $book) {
            $total += $book->price;
        }
        return $total;
    }
}
