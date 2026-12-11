import { User } from '../domain/model/user';
import { UserRepository } from '../domain/port/user-repository';

export class InMemoryUserRepository implements UserRepository {
    private users = new Map<number, User>();

    async findById(id: number): Promise<User | null> {
        return this.users.get(id) ?? null;
    }

    async save(user: User): Promise<void> {
        this.users.set(user.id, user);
    }
}
