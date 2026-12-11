<?php

declare(strict_types=1);

namespace Bookshop\Application;

use Bookshop\Domain\Port\BookRepositoryInterface;

class ListBooksUseCase
{
    public function __construct(
        private readonly BookRepositoryInterface $bookRepo,
    ) {}

    /** @return array<array{title: string, price: float}> */
    public function execute(): array
    {
        $books = $this->bookRepo->findAll();
        return array_map(
            fn($book) => ['title' => $book->title, 'price' => $book->price],
            $books,
        );
    }
}
