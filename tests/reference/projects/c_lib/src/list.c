#include <stdlib.h>
#include "list.h"

List *list_create(void) {
    List *list = malloc(sizeof(List));
    list->head = NULL;
    list->size = 0;
    return list;
}

void list_append(List *list, int value) {
    struct Node *node = malloc(sizeof(struct Node));
    node->value = value;
    node->next = list->head;
    list->head = node;
    list->size++;
}

int list_sum(const List *list) {
    int total = 0;
    struct Node *cur = list->head;
    while (cur != NULL) {
        total += cur->value;
        cur = cur->next;
    }
    return total;
}

void list_free(List *list) {
    struct Node *cur = list->head;
    while (cur != NULL) {
        struct Node *next = cur->next;
        free(cur);
        cur = next;
    }
    free(list);
}
