#!/usr/bin/env bash
set -euo pipefail

DB_USER="${DB_USER:-chief}"
DB_PASS="${DB_PASS:-chief}"
DB_NAME="${DB_NAME:-chief_of_staff}"

echo "=== Chief of Staff — Dev Setup ==="

# 1. Install PostgreSQL if not present
if ! command -v psql &>/dev/null; then
    echo "Installing PostgreSQL..."
    sudo apt-get update -qq
    sudo apt-get install -y -qq postgresql postgresql-contrib
fi

# 2. Get PostgreSQL major version
PG_VERSION=$(pg_config --version | grep -oP '\d+' | head -1)
echo "PostgreSQL version: $PG_VERSION"

# 3. Install pgvector
if ! dpkg -l | grep -q "postgresql-${PG_VERSION}-pgvector"; then
    echo "Installing pgvector..."
    # Try apt first
    if sudo apt-get install -y -qq "postgresql-${PG_VERSION}-pgvector" 2>/dev/null; then
        echo "pgvector installed via apt."
    else
        echo "Building pgvector from source..."
        sudo apt-get install -y -qq build-essential postgresql-server-dev-${PG_VERSION} git
        TMPDIR=$(mktemp -d)
        git clone --branch v0.8.0 https://github.com/pgvector/pgvector.git "$TMPDIR/pgvector"
        cd "$TMPDIR/pgvector"
        make
        sudo make install
        cd -
        rm -rf "$TMPDIR"
        echo "pgvector built and installed."
    fi
fi

# 4. Start PostgreSQL
echo "Starting PostgreSQL..."
sudo service postgresql start

# 5. Create user and database
echo "Creating database user and database..."
sudo -u postgres psql -tc "SELECT 1 FROM pg_roles WHERE rolname='${DB_USER}'" | grep -q 1 \
    || sudo -u postgres psql -c "CREATE ROLE ${DB_USER} WITH LOGIN PASSWORD '${DB_PASS}';"

sudo -u postgres psql -tc "SELECT 1 FROM pg_database WHERE datname='${DB_NAME}'" | grep -q 1 \
    || sudo -u postgres psql -c "CREATE DATABASE ${DB_NAME} OWNER ${DB_USER};"

# 6. Enable pgvector extension
sudo -u postgres psql -d "${DB_NAME}" -c "CREATE EXTENSION IF NOT EXISTS vector;"

# 7. Grant privileges
sudo -u postgres psql -c "GRANT ALL PRIVILEGES ON DATABASE ${DB_NAME} TO ${DB_USER};"
sudo -u postgres psql -d "${DB_NAME}" -c "GRANT ALL ON SCHEMA public TO ${DB_USER};"

echo ""
echo "=== Database ready ==="
echo "  URL: postgresql+asyncpg://${DB_USER}:${DB_PASS}@localhost:5432/${DB_NAME}"
echo ""

# 8. Run migrations
echo "Running Alembic migrations..."
cd "$(dirname "$0")/../.."
uv run alembic upgrade head

echo ""
echo "=== Setup complete ==="
