<?php

declare(strict_types=1);

namespace Bookshop\Domain\Port;

use Bookshop\Domain\Model\Book;

interface BookRepositoryInterface
{
    public function findById(int $id): ?Book;

    /** @return Book[] */
    public function findAll(): array;
}
