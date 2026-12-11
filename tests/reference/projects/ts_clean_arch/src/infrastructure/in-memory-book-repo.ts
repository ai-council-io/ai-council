import { Book } from '../domain/model/book';
import { BookRepository } from '../domain/port/book-repository';

export class InMemoryBookRepository implements BookRepository {
    private books = new Map<number, Book>();

    async findById(id: number): Promise<Book | null> {
        return this.books.get(id) ?? null;
    }

    async findAll(): Promise<Book[]> {
        return Array.from(this.books.values());
    }
}
