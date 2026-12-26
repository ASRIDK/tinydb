#ifndef TINYDB_STATEMENT_H
#define TINYDB_STATEMENT_H

#include "input.h"
#include "row.h"

typedef enum {
    PREPARE_SUCCESS,
    PREPARE_NEGATIVE_ID,
    PREPARE_STRING_TOO_LONG,
    PREPARE_SYNTAX_ERROR,
    PREPARE_UNRECOGNIZED_STATEMENT
} PrepareResult;

typedef enum {
    STATEMENT_INSERT,
    STATEMENT_SELECT,
    STATEMENT_COUNT,
    STATEMENT_UPDATE,
    STATEMENT_MIN,
    STATEMENT_MAX,
    STATEMENT_HEAD,
    STATEMENT_TAIL,
    STATEMENT_EXISTS,
    STATEMENT_NEXT,
    STATEMENT_PREV,
    STATEMENT_RANK,
    STATEMENT_NTH,
    STATEMENT_MEDIAN
} StatementType;

typedef struct {
    StatementType type;
    Row row_to_insert;   /* used by insert and update statements */
    int select_by_id;    /* nonzero if a select is restricted to one id */
    uint32_t select_id;  /* the id to look up (or the range start) */
    int select_range;    /* nonzero if a select covers select_id..select_high */
    uint32_t select_high; /* inclusive range end when select_range is set */
    uint32_t head_limit;  /* number of rows printed by head or tail */
} Statement;

/* Compiles a line of SQL into a Statement. Tokenizes the input buffer in place. */
PrepareResult prepare_statement(InputBuffer *input, Statement *statement);

#endif
