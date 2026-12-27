#include "Storage.hpp"

namespace vsfs {
static void check(int rc, sqlite3 *db) {
    if (rc != SQLITE_OK)
        fail(rc == SQLITE_FULL ? ENOSPC : EIO,
             "HOT database: " + string(db ? sqlite3_errmsg(db) : sqlite3_errstr(rc)));
}
Statement::Statement(sqlite3 *db, const char *sql) {
    check(sqlite3_prepare_v2(db, sql, -1, &q, nullptr), db);
}
Statement &Statement::bind(int n, const string &s) {
    check(sqlite3_bind_text(q, n, s.data(), static_cast<int>(s.size()), SQLITE_TRANSIENT),
          sqlite3_db_handle(q));
    return *this;
}
Statement &Statement::bind(int n, int64_t value) {
    check(sqlite3_bind_int64(q, n, value), sqlite3_db_handle(q));
    return *this;
}
bool Statement::next() {
    auto rc = sqlite3_step(q);
    if (rc == SQLITE_ROW)
        return true;
    if (rc == SQLITE_DONE)
        return false;
    check(rc, sqlite3_db_handle(q));
    return false;
}
string Statement::text(int n) const {
    auto s = sqlite3_column_text(q, n);
    return s ? string(reinterpret_cast<const char *>(s), sqlite3_column_bytes(q, n)) : "";
}
Database::Database(const string &path, bool readOnly) {
    int flags = SQLITE_OPEN_FULLMUTEX | SQLITE_OPEN_NOFOLLOW |
                (readOnly ? SQLITE_OPEN_READONLY : SQLITE_OPEN_READWRITE | SQLITE_OPEN_CREATE);
    try {
        check(sqlite3_open_v2(path.c_str(), &db, flags, nullptr), db);
        sqlite3_busy_timeout(db, 4000);
        exec("PRAGMA trusted_schema=OFF;");
        if (!readOnly)
            exec("PRAGMA journal_mode=WAL; PRAGMA synchronous=FULL; PRAGMA foreign_keys=ON;");
    } catch (...) {
        if (db)
            sqlite3_close(db);
        throw;
    }
}
void Database::exec(const char *sql) {
    std::lock_guard guard(gate);
    check(sqlite3_exec(db, sql, nullptr, nullptr, nullptr), db);
}
void Database::query(const char *sql, const std::function<void(Statement &)> &f) {
    std::lock_guard guard(gate);
    Statement q(db, sql);
    f(q);
}
void Database::transaction(const std::function<void()> &f) {
    std::lock_guard guard(gate);
    exec("BEGIN IMMEDIATE");
    try {
        f();
        exec("COMMIT");
    } catch (...) {
        sqlite3_exec(db, "ROLLBACK", nullptr, nullptr, nullptr);
        throw;
    }
}
void Database::prepare(const string &identity) {
    query("PRAGMA quick_check(1)", [](auto &q) {
        require(q.next() && q.text(0) == "ok", EIO,
                "HOT index needs recovery. Preserve the entire HOT folder");
    });
    query("PRAGMA user_version", [](auto &q) {
        require(q.next() && q.number(0) <= 1, ENOTSUP, "This HOT folder needs a newer version of vsFS");
    });
    transaction([&] {
        exec(R"SQL(
            CREATE TABLE IF NOT EXISTS source(id INTEGER PRIMARY KEY CHECK(id=1), root TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS objects(
                key TEXT PRIMARY KEY, digest TEXT NOT NULL, size INTEGER NOT NULL, touched INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS ranges(
                key TEXT PRIMARY KEY REFERENCES objects(key) ON DELETE CASCADE,
                path TEXT NOT NULL, start INTEGER NOT NULL, stamp TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS byPath ON ranges(path);
            CREATE TABLE IF NOT EXISTS peer_fills(
                key TEXT PRIMARY KEY REFERENCES objects(key) ON DELETE CASCADE);
            CREATE TABLE IF NOT EXISTS pending(
                name TEXT PRIMARY KEY, path TEXT NOT NULL, id TEXT UNIQUE NOT NULL,
                base TEXT NOT NULL, digest TEXT NOT NULL, directory INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS incomplete(
                id TEXT PRIMARY KEY REFERENCES pending(id) ON DELETE CASCADE);
            CREATE TABLE IF NOT EXISTS offline_nodes(
                name TEXT PRIMARY KEY, path TEXT NOT NULL, parent TEXT NOT NULL, stamp TEXT NOT NULL,
                mode INTEGER NOT NULL, changed INTEGER NOT NULL, nanos INTEGER NOT NULL);
            CREATE INDEX IF NOT EXISTS offline_parent ON offline_nodes(parent);
            CREATE TABLE IF NOT EXISTS replica_files(
                name TEXT PRIMARY KEY REFERENCES offline_nodes(name) ON DELETE CASCADE,
                stamp TEXT NOT NULL, token TEXT NOT NULL, config TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS replica_config ON replica_files(config);
            CREATE TABLE IF NOT EXISTS offline_volume(
                id INTEGER PRIMARY KEY CHECK(id=1), anchor TEXT NOT NULL, mount TEXT NOT NULL,
                bsize INTEGER NOT NULL, blocks INTEGER NOT NULL, free INTEGER NOT NULL,
                available INTEGER NOT NULL, files INTEGER NOT NULL, ffree INTEGER NOT NULL);
            PRAGMA user_version=1;
        )SQL");
        query("INSERT OR IGNORE INTO source(id,root) VALUES (1,?)",
              [&](auto &q) { q.bind(1, identity).next(); });
        query("SELECT root FROM source WHERE id=1", [&](auto &q) {
            require(q.next() && q.text(0) == identity, EXDEV,
                    "This HOT folder belongs to another COLD library. Choose a separate HOT folder");
        });
    });
}
} // namespace vsfs
