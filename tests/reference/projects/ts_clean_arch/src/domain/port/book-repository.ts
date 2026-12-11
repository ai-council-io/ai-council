import { Book } from '../model/book';

export interface BookRepository {
    findById(id: number): Promise<Book | null>;
    findAll(): Promise<Book[]>;
}
