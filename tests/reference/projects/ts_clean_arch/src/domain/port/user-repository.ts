import { User } from '../model/user';

export interface UserRepository {
    findById(id: number): Promise<User | null>;
    save(user: User): Promise<void>;
}
