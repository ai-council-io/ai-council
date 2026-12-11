import { Order } from '../domain/model/order';
import { UserRepository } from '../domain/port/user-repository';
import { BookRepository } from '../domain/port/book-repository';
import { OrderRepository } from '../domain/port/order-repository';

export class CreateOrderUseCase {
    constructor(
        private userRepo: UserRepository,
        private bookRepo: BookRepository,
        private orderRepo: OrderRepository,
    ) {}

    async execute(userId: number, bookIds: number[]): Promise<Order> {
        const user = await this.userRepo.findById(userId);
        if (!user) throw new Error(`User not found: ${userId}`);

        const books = await Promise.all(
            bookIds.map(id => this.bookRepo.findById(id))
        );

        const order: Order = {
            id: Math.floor(Math.random() * 10000),
            user,
            items: books.filter((b): b is NonNullable<typeof b> => b !== null),
        };

        await this.orderRepo.save(order);
        return order;
    }
}
