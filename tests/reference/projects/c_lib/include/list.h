#ifndef C_LIB_LIST_H
#define C_LIB_LIST_H

#include <stddef.h>

struct Node {
    int value;
    struct Node *next;
};

typedef struct {
    struct Node *head;
    size_t size;
} List;

List *list_create(void);
void list_append(List *list, int value);
int list_sum(const List *list);
void list_free(List *list);

#endif
