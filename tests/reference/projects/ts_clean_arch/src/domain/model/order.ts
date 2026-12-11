import { User } from './user';
import { Book } from './book';

export interface Order {
    id: number;
    user: User;
    items: Book[];
}

export function calculateTotal(order: Order): number {
    return order.items.reduce((sum, book) => sum + book.price, 0);
}
