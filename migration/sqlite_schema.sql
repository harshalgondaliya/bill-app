BEGIN TRANSACTION;
CREATE TABLE bill_items (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            bill_id INTEGER NOT NULL,
            product_id INTEGER NOT NULL,
            quantity INTEGER NOT NULL,
            rate REAL NOT NULL,
            amount REAL NOT NULL, item_type TEXT NOT NULL DEFAULT 'outgoing',
            FOREIGN KEY (bill_id) REFERENCES bills(id),
            FOREIGN KEY (product_id) REFERENCES products(id)
        );
CREATE TABLE bills (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            bill_number TEXT NOT NULL UNIQUE,
            distributor_id INTEGER NOT NULL,
            bill_date TEXT NOT NULL, notes TEXT, online_payment REAL NOT NULL DEFAULT 0, payment_method TEXT, payment_reference TEXT, distributor_share REAL NOT NULL DEFAULT 0, our_share REAL NOT NULL DEFAULT 0, final_amount REAL NOT NULL DEFAULT 0, created_at TEXT, updated_at TEXT,
            FOREIGN KEY (distributor_id) REFERENCES distributors(id)
        );
CREATE TABLE distributors (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            phone TEXT,
            address TEXT
        , gstin TEXT, state TEXT, state_code TEXT, opening_balance REAL NOT NULL DEFAULT 0, active INTEGER NOT NULL DEFAULT 1, aadhaar TEXT);
CREATE TABLE expenses(
        id INTEGER PRIMARY KEY AUTOINCREMENT, expense_date TEXT NOT NULL,
        category TEXT NOT NULL, description TEXT, amount REAL NOT NULL,
        payment_method TEXT, reference TEXT, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    );
CREATE TABLE payments(
        id INTEGER PRIMARY KEY AUTOINCREMENT, distributor_id INTEGER NOT NULL,
        payment_date TEXT NOT NULL, amount REAL NOT NULL, payment_method TEXT,
        reference TEXT, notes TEXT, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY(distributor_id) REFERENCES distributors(id)
    );
CREATE TABLE products (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            price REAL NOT NULL
        , hsn_code TEXT, unit TEXT NOT NULL DEFAULT 'PCS', active INTEGER NOT NULL DEFAULT 1);
CREATE TABLE settings(
        id INTEGER PRIMARY KEY CHECK(id=1),
        business_name TEXT NOT NULL DEFAULT 'Bhumi Ice-Cream',
        factory_name TEXT, address TEXT, phone TEXT, email TEXT, gstin TEXT,
        state TEXT, state_code TEXT, place_of_supply TEXT, logo_path TEXT
    );
DELETE FROM "sqlite_sequence";
COMMIT;
