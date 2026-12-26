#include "statement.h"

#include <errno.h>
#include <stdlib.h>
#include <string.h>

static PrepareResult prepare_row(InputBuffer *input, Statement *statement, StatementType type) {
    statement->type = type;

    strtok(input->buffer, " ");
    char *id_string = strtok(NULL, " ");
    char *username = strtok(NULL, " ");
    char *email = strtok(NULL, " ");
    char *extra = strtok(NULL, " ");
    if (id_string == NULL || username == NULL || email == NULL || extra != NULL) {
        return PREPARE_SYNTAX_ERROR;
    }

    char *end = NULL;
    long id = strtol(id_string, &end, 10);
    if (*end != '\0') {
        return PREPARE_SYNTAX_ERROR;
    }
    if (id < 0) {
        return PREPARE_NEGATIVE_ID;
    }
    if (id > UINT32_MAX) {
        return PREPARE_SYNTAX_ERROR;
    }
    if (strlen(username) > COLUMN_USERNAME_SIZE || strlen(email) > COLUMN_EMAIL_SIZE) {
        return PREPARE_STRING_TOO_LONG;
    }

    statement->row_to_insert.id = (uint32_t)id;
    strcpy(statement->row_to_insert.username, username);
    strcpy(statement->row_to_insert.email, email);
    return PREPARE_SUCCESS;
}

static PrepareResult prepare_insert(InputBuffer *input, Statement *statement) {
    return prepare_row(input, statement, STATEMENT_INSERT);
}

static PrepareResult prepare_update(InputBuffer *input, Statement *statement) {
    return prepare_row(input, statement, STATEMENT_UPDATE);
}

/* Parses a decimal id token into `out`. */
static PrepareResult parse_id(const char *token, uint32_t *out) {
    char *end = NULL;
    errno = 0;
    long id = strtol(token, &end, 10);
    if (*end != '\0' || errno == ERANGE || id > UINT32_MAX) {
        return PREPARE_SYNTAX_ERROR;
    }
    if (id < 0) {
        return PREPARE_NEGATIVE_ID;
    }
    *out = (uint32_t)id;
    return PREPARE_SUCCESS;
}

/* Parses "head <n>" / "tail <n>": the number of rows to print from the start / end. */
static PrepareResult prepare_head(InputBuffer *input, Statement *statement, StatementType type) {
    statement->type = type;
    strtok(input->buffer, " ");
    char *n_string = strtok(NULL, " ");
    if (n_string == NULL || strtok(NULL, " ") != NULL) {
        return PREPARE_SYNTAX_ERROR;
    }
    return parse_id(n_string, &statement->head_limit);
}

/* Parses "exists <id>". */
static PrepareResult prepare_exists(InputBuffer *input, Statement *statement) {
    statement->type = STATEMENT_EXISTS;
    strtok(input->buffer, " ");
    char *id_string = strtok(NULL, " ");
    if (id_string == NULL || strtok(NULL, " ") != NULL) {
        return PREPARE_SYNTAX_ERROR;
    }
    return parse_id(id_string, &statement->select_id);
}

/* Parses "next <id>": the first row with an id strictly greater than <id>. */
static PrepareResult prepare_next(InputBuffer *input, Statement *statement) {
    statement->type = STATEMENT_NEXT;
    strtok(input->buffer, " ");
    char *id_string = strtok(NULL, " ");
    if (id_string == NULL || strtok(NULL, " ") != NULL) {
        return PREPARE_SYNTAX_ERROR;
    }
    return parse_id(id_string, &statement->select_id);
}

/* Parses "prev <id>": the last row with an id strictly smaller than <id>. */
static PrepareResult prepare_prev(InputBuffer *input, Statement *statement) {
    statement->type = STATEMENT_PREV;
    strtok(input->buffer, " ");
    char *id_string = strtok(NULL, " ");
    if (id_string == NULL || strtok(NULL, " ") != NULL) {
        return PREPARE_SYNTAX_ERROR;
    }
    return parse_id(id_string, &statement->select_id);
}

/* Parses "rank <id>": the number of rows with an id strictly smaller than <id>. */
static PrepareResult prepare_rank(InputBuffer *input, Statement *statement) {
    statement->type = STATEMENT_RANK;
    strtok(input->buffer, " ");
    char *id_string = strtok(NULL, " ");
    if (id_string == NULL || strtok(NULL, " ") != NULL) {
        return PREPARE_SYNTAX_ERROR;
    }
    return parse_id(id_string, &statement->select_id);
}

/* Parses "nth <n>": the n-th row (1-based) in key order, the inverse of rank. */
static PrepareResult prepare_nth(InputBuffer *input, Statement *statement) {
    statement->type = STATEMENT_NTH;
    strtok(input->buffer, " ");
    char *n_string = strtok(NULL, " ");
    if (n_string == NULL || strtok(NULL, " ") != NULL) {
        return PREPARE_SYNTAX_ERROR;
    }
    return parse_id(n_string, &statement->head_limit);
}

/* Parses the optional "<low> <high>" range of count. */
static PrepareResult prepare_count(InputBuffer *input, Statement *statement) {
    statement->type = STATEMENT_COUNT;
    statement->select_by_id = 0;
    statement->select_range = 0;
    strtok(input->buffer, " ");
    char *low_string = strtok(NULL, " ");
    if (low_string == NULL) {
        return PREPARE_SUCCESS;
    }
    char *high_string = strtok(NULL, " ");
    char *extra = strtok(NULL, " ");
    if (high_string == NULL || extra != NULL) {
        return PREPARE_SYNTAX_ERROR;
    }
    PrepareResult result = parse_id(low_string, &statement->select_id);
    if (result != PREPARE_SUCCESS) {
        return result;
    }
    result = parse_id(high_string, &statement->select_high);
    if (result != PREPARE_SUCCESS) {
        return result;
    }
    if (statement->select_id > statement->select_high) {
        return PREPARE_SYNTAX_ERROR;
    }
    statement->select_range = 1;
    return PREPARE_SUCCESS;
}

static PrepareResult prepare_select(InputBuffer *input, Statement *statement) {
    statement->type = STATEMENT_SELECT;
    statement->select_by_id = 0;
    statement->select_range = 0;
    if (input->buffer[6] == '\0') {
        return PREPARE_SUCCESS;
    }

    strtok(input->buffer, " ");
    char *id_string = strtok(NULL, " ");
    char *high_string = strtok(NULL, " ");
    char *extra = strtok(NULL, " ");
    if (id_string == NULL || extra != NULL) {
        return PREPARE_SYNTAX_ERROR;
    }

    PrepareResult result = parse_id(id_string, &statement->select_id);
    if (result != PREPARE_SUCCESS) {
        return result;
    }
    if (high_string == NULL) {
        statement->select_by_id = 1;
        return PREPARE_SUCCESS;
    }

    result = parse_id(high_string, &statement->select_high);
    if (result != PREPARE_SUCCESS) {
        return result;
    }
    if (statement->select_id > statement->select_high) {
        return PREPARE_SYNTAX_ERROR;
    }
    statement->select_range = 1;
    return PREPARE_SUCCESS;
}

PrepareResult prepare_statement(InputBuffer *input, Statement *statement) {
    /* Match the whole keyword so e.g. "insertx 1 a b" is not accepted. */
    if (strncmp(input->buffer, "insert", 6) == 0 &&
        (input->buffer[6] == ' ' || input->buffer[6] == '\0')) {
        return prepare_insert(input, statement);
    }
    if (strncmp(input->buffer, "select", 6) == 0 &&
        (input->buffer[6] == ' ' || input->buffer[6] == '\0')) {
        return prepare_select(input, statement);
    }
    if (strncmp(input->buffer, "update", 6) == 0 &&
        (input->buffer[6] == ' ' || input->buffer[6] == '\0')) {
        return prepare_update(input, statement);
    }
    if (strncmp(input->buffer, "count", 5) == 0 &&
        (input->buffer[5] == ' ' || input->buffer[5] == '\0')) {
        return prepare_count(input, statement);
    }
    if (strncmp(input->buffer, "exists", 6) == 0 &&
        (input->buffer[6] == ' ' || input->buffer[6] == '\0')) {
        return prepare_exists(input, statement);
    }
    if (strncmp(input->buffer, "next", 4) == 0 &&
        (input->buffer[4] == ' ' || input->buffer[4] == '\0')) {
        return prepare_next(input, statement);
    }
    if (strncmp(input->buffer, "prev", 4) == 0 &&
        (input->buffer[4] == ' ' || input->buffer[4] == '\0')) {
        return prepare_prev(input, statement);
    }
    if (strncmp(input->buffer, "rank", 4) == 0 &&
        (input->buffer[4] == ' ' || input->buffer[4] == '\0')) {
        return prepare_rank(input, statement);
    }
    if (strncmp(input->buffer, "nth", 3) == 0 &&
        (input->buffer[3] == ' ' || input->buffer[3] == '\0')) {
        return prepare_nth(input, statement);
    }
    if (strncmp(input->buffer, "head", 4) == 0 &&
        (input->buffer[4] == ' ' || input->buffer[4] == '\0')) {
        return prepare_head(input, statement, STATEMENT_HEAD);
    }
    if (strncmp(input->buffer, "tail", 4) == 0 &&
        (input->buffer[4] == ' ' || input->buffer[4] == '\0')) {
        return prepare_head(input, statement, STATEMENT_TAIL);
    }
    if (strncmp(input->buffer, "min", 3) == 0 &&
        (input->buffer[3] == ' ' || input->buffer[3] == '\0')) {
        statement->type = STATEMENT_MIN;
        strtok(input->buffer, " ");
        return strtok(NULL, " ") == NULL ? PREPARE_SUCCESS : PREPARE_SYNTAX_ERROR;
    }
    if (strncmp(input->buffer, "max", 3) == 0 &&
        (input->buffer[3] == ' ' || input->buffer[3] == '\0')) {
        statement->type = STATEMENT_MAX;
        strtok(input->buffer, " ");
        return strtok(NULL, " ") == NULL ? PREPARE_SUCCESS : PREPARE_SYNTAX_ERROR;
    }
    if (strncmp(input->buffer, "median", 6) == 0 &&
        (input->buffer[6] == ' ' || input->buffer[6] == '\0')) {
        statement->type = STATEMENT_MEDIAN;
        strtok(input->buffer, " ");
        return strtok(NULL, " ") == NULL ? PREPARE_SUCCESS : PREPARE_SYNTAX_ERROR;
    }
    return PREPARE_UNRECOGNIZED_STATEMENT;
}
