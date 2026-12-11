<?php

declare(strict_types=1);

namespace Bookshop\Domain\Model;

class Book
{
    public function __construct(
        public readonly int $id,
        public readonly string $title,
        public readonly string $author,
        public readonly float $price,
    ) {}
}
