import { CreateOrderUseCase } from '../application/create-order';
import { ListBooksUseCase } from '../application/list-books';

export function createOrderHandler(useCase: CreateOrderUseCase) {
    return async (userId: number, bookIds: number[]) => {
        const order = await useCase.execute(userId, bookIds);
        return { orderId: order.id, total: order.items.length };
    };
}

export function listBooksHandler(useCase: ListBooksUseCase) {
    return async () => {
        return useCase.execute();
    };
}
