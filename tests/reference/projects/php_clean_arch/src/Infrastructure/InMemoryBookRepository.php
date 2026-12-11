<?php

declare(strict_types=1);

namespace Bookshop\Infrastructure;

use Bookshop\Domain\Model\Book;
use Bookshop\Domain\Port\BookRepositoryInterface;

class InMemoryBookRepository implements BookRepositoryInterface
{
    /** @var array<int, Book> */
    private array $books = [];

    public function findById(int $id): ?Book
    {
        return $this->books[$id] ?? null;
    }

    /** @return Book[] */
    public function findAll(): array
    {
        return array_values($this->books);
    }
}
