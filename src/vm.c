#include "vm.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "btree.h"
#include "cursor.h"

/* Walks the subtree at `page_num`, adding its leaf count and row count to the totals. */
static void collect_stats(Pager *pager, uint32_t page_num, unsigned long *leaves, unsigned long *rows) {
    void *node = get_page(pager, page_num);
    if (get_node_type(node) == NODE_LEAF) {
        (*leaves)++;
        *rows += leaf_node_num_cells(node);
        return;
    }
    uint32_t num_keys = internal_node_num_keys(node);
    for (uint32_t i = 0; i < num_keys; i++) {
        collect_stats(pager, internal_node_child(node, i), leaves, rows);
    }
    collect_stats(pager, internal_node_right_child(node), leaves, rows);
}

MetaCommandResult do_meta_command(const InputBuffer *input, Table *table) {
    if (strcmp(input->buffer, ".exit") == 0) {
        return META_COMMAND_EXIT;
    }
    if (strcmp(input->buffer, ".btree") == 0) {
        printf("Tree:\n");
        print_tree(table->pager, table->root_page_num, 0);
        return META_COMMAND_SUCCESS;
    }
    if (strcmp(input->buffer, ".constants") == 0) {
        printf("Constants:\n");
        print_constants();
        return META_COMMAND_SUCCESS;
    }
    if (strcmp(input->buffer, ".stats") == 0) {
        unsigned long leaves = 0;
        unsigned long rows = 0;
        collect_stats(table->pager, table->root_page_num, &leaves, &rows);
        printf("Stats:\n");
        printf("Rows: %lu\n", rows);
        printf("Leaves: %lu\n", leaves);
        printf("Height: %u\n", tree_height(table->pager, table->root_page_num));
        printf("Pages: %u\n", table->pager->num_pages);
        return META_COMMAND_SUCCESS;
    }
    if (strcmp(input->buffer, ".schema") == 0) {
        printf("Schema:\n");
        printf("  id        UINT32 PRIMARY KEY\n");
        printf("  username  VARCHAR(%d)\n", COLUMN_USERNAME_SIZE);
        printf("  email     VARCHAR(%d)\n", COLUMN_EMAIL_SIZE);
        return META_COMMAND_SUCCESS;
    }
    if (strcmp(input->buffer, ".dump") == 0) {
        /* Emits one replayable insert statement per row, in key order. */
        Cursor *cursor = table_start(table);
        while (!cursor->end_of_table) {
            Row row;
            deserialize_row(cursor_value(cursor), &row);
            printf("insert %u %s %s\n", row.id, row.username, row.email);
            cursor_advance(cursor);
        }
        free(cursor);
        return META_COMMAND_SUCCESS;
    }
    if (strcmp(input->buffer, ".help") == 0) {
        printf("Commands:\n");
        printf("  insert <id> <username> <email>  Insert a row\n");
        printf("  select [<id> [<high>]]          Print all rows, the row with that id, or ids in a range\n");
        printf("  update <id> <username> <email>  Replace the row with that id\n");
        printf("  count [<low> <high>]            Print the number of rows, optionally within an id range\n");
        printf("  head <n>                        Print the first n rows in key order\n");
        printf("  tail <n>                        Print the last n rows in key order\n");
        printf("  exists <id>                     Print true if a row with that id exists, else false\n");
        printf("  next <id>                       Print the first row with an id greater than <id>\n");
        printf("  prev <id>                       Print the last row with an id smaller than <id>\n");
        printf("  rank <id>                       Print the number of rows with an id smaller than <id>\n");
        printf("  nth <n>                         Print the n-th row (1-based) in key order\n");
        printf("  median                          Print the middle row in key order (the lower one if even)\n");
        printf("  min | max                       Print the row with the lowest or highest id\n");
        printf("  .btree                          Print the B+ tree structure\n");
        printf("  .constants                      Print the binary layout constants\n");
        printf("  .stats                          Print row, leaf, height and page counts\n");
        printf("  .schema                         Print the table schema\n");
        printf("  .dump                           Print an insert statement for every row\n");
        printf("  .help                           Show this message\n");
        printf("  .exit                           Flush to disk and exit\n");
        return META_COMMAND_SUCCESS;
    }
    return META_COMMAND_UNRECOGNIZED_COMMAND;
}

static ExecuteResult execute_insert(const Statement *statement, Table *table) {
    /* Worst case, an insert splits every level and grows a new root. */
    uint32_t pages_needed = tree_height(table->pager, table->root_page_num) + 1;
    if (table->pager->num_pages + pages_needed > TABLE_MAX_PAGES) {
        return EXECUTE_TABLE_FULL;
    }

    const Row *row = &statement->row_to_insert;
    Cursor *cursor = table_find(table, row->id);
    void *node = get_page(table->pager, cursor->page_num);

    if (cursor->cell_num < leaf_node_num_cells(node) &&
        leaf_node_key(node, cursor->cell_num) == row->id) {
        free(cursor);
        return EXECUTE_DUPLICATE_KEY;
    }

    leaf_node_insert(cursor, row->id, row);
    free(cursor);
    return EXECUTE_SUCCESS;
}

/* Positions a cursor on the first row with id >= `low`. The search can land one past the last
 * cell of a leaf, in which case the cursor hops to the next row (or the end of the table). */
static Cursor *cursor_at_range_start(Table *table, uint32_t low) {
    Cursor *cursor = table_find(table, low);
    void *node = get_page(table->pager, cursor->page_num);
    uint32_t cells = leaf_node_num_cells(node);
    if (cursor->cell_num >= cells) {
        if (cells == 0) {
            cursor->end_of_table = true;
        } else {
            cursor->cell_num = cells - 1;
            cursor_advance(cursor);
        }
    }
    return cursor;
}

static ExecuteResult execute_select(const Statement *statement, Table *table) {
    if (statement->select_by_id) {
        Cursor *found = table_find(table, statement->select_id);
        void *node = get_page(table->pager, found->page_num);
        if (found->cell_num < leaf_node_num_cells(node) &&
            leaf_node_key(node, found->cell_num) == statement->select_id) {
            Row row;
            deserialize_row(cursor_value(found), &row);
            print_row(&row);
        }
        free(found);
        return EXECUTE_SUCCESS;
    }

    Cursor *cursor = statement->select_range
        ? cursor_at_range_start(table, statement->select_id)
        : table_start(table);
    Row row;
    while (!cursor->end_of_table) {
        deserialize_row(cursor_value(cursor), &row);
        if (statement->select_range && row.id > statement->select_high) {
            break;
        }
        print_row(&row);
        cursor_advance(cursor);
    }
    free(cursor);
    return EXECUTE_SUCCESS;
}

static ExecuteResult execute_update(const Statement *statement, Table *table) {
    const Row *row = &statement->row_to_insert;
    Cursor *cursor = table_find(table, row->id);
    void *node = get_page(table->pager, cursor->page_num);

    if (cursor->cell_num >= leaf_node_num_cells(node) ||
        leaf_node_key(node, cursor->cell_num) != row->id) {
        free(cursor);
        return EXECUTE_KEY_NOT_FOUND;
    }

    serialize_row(row, cursor_value(cursor));
    free(cursor);
    return EXECUTE_SUCCESS;
}

static ExecuteResult execute_count(const Statement *statement, Table *table) {
    Cursor *cursor = statement->select_range ? cursor_at_range_start(table, statement->select_id)
                                             : table_start(table);
    unsigned long count = 0;
    while (!cursor->end_of_table) {
        if (statement->select_range) {
            Row row;
            deserialize_row(cursor_value(cursor), &row);
            if (row.id > statement->select_high) {
                break;
            }
        }
        count++;
        cursor_advance(cursor);
    }
    free(cursor);
    printf("Count: %lu\n", count);
    return EXECUTE_SUCCESS;
}

/* Prints up to `head_limit` rows from the start of the table, in key order. */
static ExecuteResult execute_head(const Statement *statement, Table *table) {
    Cursor *cursor = table_start(table);
    uint32_t printed = 0;
    while (!cursor->end_of_table && printed < statement->head_limit) {
        Row row;
        deserialize_row(cursor_value(cursor), &row);
        print_row(&row);
        printed++;
        cursor_advance(cursor);
    }
    free(cursor);
    return EXECUTE_SUCCESS;
}

/* Prints the last `head_limit` rows in key order: counts the rows, then skips all but the tail. */
static ExecuteResult execute_tail(const Statement *statement, Table *table) {
    Cursor *cursor = table_start(table);
    uint32_t total = 0;
    while (!cursor->end_of_table) {
        total++;
        cursor_advance(cursor);
    }
    free(cursor);

    uint32_t skip = total > statement->head_limit ? total - statement->head_limit : 0;
    cursor = table_start(table);
    for (uint32_t i = 0; i < skip; i++) {
        cursor_advance(cursor);
    }
    while (!cursor->end_of_table) {
        Row row;
        deserialize_row(cursor_value(cursor), &row);
        print_row(&row);
        cursor_advance(cursor);
    }
    free(cursor);
    return EXECUTE_SUCCESS;
}

/* Prints "true" if a row with the given id exists and "false" otherwise. */
static ExecuteResult execute_exists(const Statement *statement, Table *table) {
    Cursor *found = table_find(table, statement->select_id);
    void *node = get_page(table->pager, found->page_num);
    int present = found->cell_num < leaf_node_num_cells(node) &&
                  leaf_node_key(node, found->cell_num) == statement->select_id;
    printf("%s\n", present ? "true" : "false");
    free(found);
    return EXECUTE_SUCCESS;
}

/* Prints the first row whose id is strictly greater than `select_id`; prints nothing if none. */
static ExecuteResult execute_next(const Statement *statement, Table *table) {
    if (statement->select_id == UINT32_MAX) {
        return EXECUTE_SUCCESS;
    }
    Cursor *cursor = cursor_at_range_start(table, statement->select_id + 1);
    if (!cursor->end_of_table) {
        Row row;
        deserialize_row(cursor_value(cursor), &row);
        print_row(&row);
    }
    free(cursor);
    return EXECUTE_SUCCESS;
}

/* Prints the last row whose id is strictly smaller than `select_id`; prints nothing if none.
 * Leaves have no back pointers, so this walks the leaf chain from the start in key order. */
static ExecuteResult execute_prev(const Statement *statement, Table *table) {
    Cursor *cursor = table_start(table);
    Row best;
    bool found = false;
    while (!cursor->end_of_table) {
        Row row;
        deserialize_row(cursor_value(cursor), &row);
        if (row.id >= statement->select_id) {
            break;
        }
        best = row;
        found = true;
        cursor_advance(cursor);
    }
    free(cursor);
    if (found) {
        print_row(&best);
    }
    return EXECUTE_SUCCESS;
}

/* Prints "Rank: <n>" where n is the number of rows with an id strictly smaller than `select_id`
 * (the zero-based position the id has, or would have, in key order). */
static ExecuteResult execute_rank(const Statement *statement, Table *table) {
    Cursor *cursor = table_start(table);
    unsigned long rank = 0;
    while (!cursor->end_of_table) {
        Row row;
        deserialize_row(cursor_value(cursor), &row);
        if (row.id >= statement->select_id) {
            break;
        }
        rank++;
        cursor_advance(cursor);
    }
    free(cursor);
    printf("Rank: %lu\n", rank);
    return EXECUTE_SUCCESS;
}

/* Prints the n-th row (1-based) in key order; prints nothing for n = 0 or past the last row. */
static ExecuteResult execute_nth(const Statement *statement, Table *table) {
    if (statement->head_limit == 0) {
        return EXECUTE_SUCCESS;
    }
    Cursor *cursor = table_start(table);
    uint32_t position = 1;
    while (!cursor->end_of_table && position < statement->head_limit) {
        cursor_advance(cursor);
        position++;
    }
    if (!cursor->end_of_table) {
        Row row;
        deserialize_row(cursor_value(cursor), &row);
        print_row(&row);
    }
    free(cursor);
    return EXECUTE_SUCCESS;
}

/* Prints the middle row in key order (the lower one when the row count is even); prints nothing
 * for an empty table. */
static ExecuteResult execute_median(Table *table) {
    unsigned long total = 0;
    Cursor *cursor = table_start(table);
    while (!cursor->end_of_table) {
        total++;
        cursor_advance(cursor);
    }
    free(cursor);
    if (total == 0) {
        return EXECUTE_SUCCESS;
    }
    unsigned long target = (total - 1) / 2;
    cursor = table_start(table);
    for (unsigned long i = 0; i < target; i++) {
        cursor_advance(cursor);
    }
    Row row;
    deserialize_row(cursor_value(cursor), &row);
    print_row(&row);
    free(cursor);
    return EXECUTE_SUCCESS;
}

/* Prints the row with the lowest id; prints nothing for an empty table. */
static ExecuteResult execute_min(Table *table) {
    Cursor *cursor = table_start(table);
    if (!cursor->end_of_table) {
        Row row;
        deserialize_row(cursor_value(cursor), &row);
        print_row(&row);
    }
    free(cursor);
    return EXECUTE_SUCCESS;
}

/* Prints the row with the highest id: descends towards the largest possible key, which lands
 * just past (or on) the last cell of the rightmost leaf. Prints nothing for an empty table. */
static ExecuteResult execute_max(Table *table) {
    Cursor *cursor = table_find(table, UINT32_MAX);
    void *node = get_page(table->pager, cursor->page_num);
    uint32_t cells = leaf_node_num_cells(node);
    if (cells > 0) {
        if (cursor->cell_num >= cells) {
            cursor->cell_num = cells - 1;
        }
        Row row;
        deserialize_row(cursor_value(cursor), &row);
        print_row(&row);
    }
    free(cursor);
    return EXECUTE_SUCCESS;
}

ExecuteResult execute_statement(const Statement *statement, Table *table) {
    switch (statement->type) {
    case STATEMENT_INSERT:
        return execute_insert(statement, table);
    case STATEMENT_SELECT:
        return execute_select(statement, table);
    case STATEMENT_UPDATE:
        return execute_update(statement, table);
    case STATEMENT_COUNT:
        return execute_count(statement, table);
    case STATEMENT_MEDIAN:
        return execute_median(table);
    case STATEMENT_MIN:
        return execute_min(table);
    case STATEMENT_MAX:
        return execute_max(table);
    case STATEMENT_HEAD:
        return execute_head(statement, table);
    case STATEMENT_TAIL:
        return execute_tail(statement, table);
    case STATEMENT_EXISTS:
        return execute_exists(statement, table);
    case STATEMENT_NEXT:
        return execute_next(statement, table);
    case STATEMENT_PREV:
        return execute_prev(statement, table);
    case STATEMENT_RANK:
        return execute_rank(statement, table);
    case STATEMENT_NTH:
        return execute_nth(statement, table);
    }
    return EXECUTE_SUCCESS;
}
