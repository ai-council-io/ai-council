import { Order } from '../model/order';

export interface OrderRepository {
    save(order: Order): Promise<void>;
    findByUserId(userId: number): Promise<Order[]>;
}
