<?php

declare(strict_types=1);

namespace Bookshop\Infrastructure;

use Bookshop\Domain\Model\User;
use Bookshop\Domain\Port\UserRepositoryInterface;

class InMemoryUserRepository implements UserRepositoryInterface
{
    /** @var array<int, User> */
    private array $users = [];

    public function findById(int $id): ?User
    {
        return $this->users[$id] ?? null;
    }

    public function save(User $user): void
    {
        $this->users[$user->id] = $user;
    }
}
