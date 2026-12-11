import { BookRepository } from '../domain/port/book-repository';

export class ListBooksUseCase {
    constructor(private bookRepo: BookRepository) {}

    async execute(): Promise<Array<{ title: string; price: number }>> {
        const books = await this.bookRepo.findAll();
        return books.map(b => ({ title: b.title, price: b.price }));
    }
}
