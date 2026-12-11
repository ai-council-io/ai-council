CC = gcc
CFLAGS = -Wall -Iinclude

app: src/list.o src/main.o
	$(CC) $(CFLAGS) -o app src/list.o src/main.o

clean:
	rm -f src/*.o app
