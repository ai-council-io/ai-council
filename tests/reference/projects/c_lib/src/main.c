#include <stdio.h>
#include "list.h"

int main(void) {
    List *list = list_create();
    list_append(list, 10);
    list_append(list, 20);
    list_append(list, 30);
    printf("sum=%d\n", list_sum(list));
    list_free(list);
    return 0;
}
