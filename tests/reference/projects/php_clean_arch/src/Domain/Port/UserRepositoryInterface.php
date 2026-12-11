<?php

declare(strict_types=1);

namespace Bookshop\Domain\Port;

use Bookshop\Domain\Model\User;

interface UserRepositoryInterface
{
    public function findById(int $id): ?User;

    public function save(User $user): void;
}
