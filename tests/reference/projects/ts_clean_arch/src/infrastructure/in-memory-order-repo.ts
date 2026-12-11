import { Order } from '../domain/model/order';
import { OrderRepository } from '../domain/port/order-repository';

export class InMemoryOrderRepository implements OrderRepository {
    private orders: Order[] = [];

    async save(order: Order): Promise<void> {
        this.orders.push(order);
    }

    async findByUserId(userId: number): Promise<Order[]> {
        return this.orders.filter(o => o.user.id === userId);
    }
}
