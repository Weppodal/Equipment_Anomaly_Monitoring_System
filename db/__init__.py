import hashlib
import os

from sqlalchemy.schema import CreateIndex, CreateTable
from db.database import Base, PROJECT_ROOT, SessionLocal, engine, get_db
from db.models import AnalyzingMethod, Parameter, Review, User, UserRole

def hash_pwd(password: str) -> str:
    return hashlib.sha256(password.encode("utf-8")).hexdigest()


def init_database():
    """Создаёт таблицы, заполняет справочники и выгружает DDL в docs/schema.sql."""
    print("Создание таблиц в PostgreSQL...")
    Base.metadata.create_all(bind=engine)

    db = SessionLocal()
    try:
        # 1. Заполняем справочник ролей (user_roles)
        roles_map = {}
        for role_name in ("operator", "engineer", "researcher"):
            role = db.query(UserRole).filter(UserRole.name == role_name).first()
            if not role:
                role = UserRole(name=role_name)
                db.add(role)
                db.flush()
            roles_map[role_name] = role.id

        # 2. Заполняем базовых пользователей по ролям
        default_users = [
            ("operator_1", "operator", hash_pwd("operator123")),
            ("engineer_1", "engineer", hash_pwd("engineer123")),
            ("researcher_1", "researcher", hash_pwd("researcher123")),
        ]
        for username, role_name, pwd_hash in default_users:
            if not db.query(User).filter(User.username == username).first():
                db.add(User(username=username, role_id=roles_map[role_name], password_hash=pwd_hash))

        # 3. Заполняем справочник методов анализа (analyzing_methods)
        for method_name in ("threshold", "isolation_forest"):
            if not db.query(AnalyzingMethod).filter(AnalyzingMethod.name == method_name).first():
                db.add(AnalyzingMethod(name=method_name))

        # 4. Заполняем справочник параметров датчиков (parameters)
        for param_name in ("temperature", "vibration", "current", "pressure"):
            if not db.query(Parameter).filter(Parameter.name == param_name).first():
                db.add(Parameter(name=param_name))

        # 5. Заполняем справочник статусов проверки событий (reviews)
        for review_name in ("confirmed", "false_alarm"):
            if not db.query(Review).filter(Review.name == review_name).first():
                db.add(Review(name=review_name))

        db.commit()
        print("Справочники и базовые пользователи успешно созданы.")
    finally:
        db.close()

    # 6. Выгружаем чистый SQL-скрипт структуры таблиц в docs/schema.sql для отчёта
    os.makedirs(os.path.join(PROJECT_ROOT, "docs"), exist_ok=True)
    sql_lines = ["-- Схема базы данных PostgreSQL для системы мониторинга аномалий оборудования\n"]
    for table in Base.metadata.sorted_tables:
        sql_lines.append(str(CreateTable(table).compile(engine)).strip() + ";\n")
        for idx in table.indexes:
            sql_lines.append(str(CreateIndex(idx).compile(engine)).strip() + ";\n")

    with open(os.path.join("docs", "schema.sql"), "w", encoding="utf-8") as f:
        f.write("\n".join(sql_lines))
    print("Чистый SQL-скрипт сохранён в docs/schema.sql")


if __name__ == "__main__":
    init_database()
