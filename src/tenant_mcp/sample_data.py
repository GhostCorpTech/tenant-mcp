"""Synthetic CRM records.

The set is small enough to read and awkward on purpose: namesakes, companies with similar names,
deals without tasks, overdue tasks, more records than one page. The generator is deterministic:
the same (locale, today) always gives the same records, apart from database ids.
"""

from __future__ import annotations

import datetime as dt
import random
from dataclasses import dataclass
from typing import Any, Literal
from uuid import UUID

from tenant_mcp.db import Conn

type Locale = Literal["en", "ru"]


@dataclass(frozen=True, slots=True)
class Texts:
    companies: tuple[tuple[str, str, str], ...]
    people: tuple[tuple[str, str], ...]
    positions: tuple[str, ...]
    products: tuple[str, ...]
    tasks: tuple[str, ...]
    notes: tuple[str, ...]
    phone: str


_EN = Texts(
    companies=(
        ("Northwind Logistics", "Logistics", "Rotterdam"),
        ("Northwind Foods", "Food production", "Utrecht"),
        ("Alder & Finch", "Legal", "Leeds"),
        ("Brightwater Clinics", "Healthcare", "Bristol"),
        ("Castellan Security", "Security", "Antwerp"),
        ("Dunmore Textiles", "Manufacturing", "Dundee"),
        ("Eastgate Property", "Real estate", "Leeds"),
        ("Fennel Kitchens", "Food production", "Ghent"),
        ("Granite Peak Tools", "Manufacturing", "Sheffield"),
        ("Harbour Lane Hotels", "Hospitality", "Bristol"),
        ("Ironbridge Rail", "Logistics", "Sheffield"),
        ("Juniper Schools", "Education", "Utrecht"),
        ("Kestrel Aviation", "Aviation", "Antwerp"),
        ("Larkspur Media", "Media", "London"),
        ("Meridian Dental", "Healthcare", "London"),
        ("Nettlefold Paper", "Manufacturing", "Dundee"),
        ("Orchard Row Farms", "Agriculture", "Ghent"),
        ("Pemberton Motors", "Automotive", "Coventry"),
        ("Quillon Software", "Software", "London"),
        ("Redstone Mining", "Mining", "Cardiff"),
        ("Saltmarsh Energy", "Energy", "Cardiff"),
        ("Tidewell Shipping", "Logistics", "Rotterdam"),
        ("Umber Studios", "Media", "Bristol"),
        ("Vantage Optics", "Manufacturing", "Coventry"),
    ),
    people=(
        ("Anna", "Smith"),
        ("Mark", "Smith"),
        ("Priya", "Nair"),
        ("Tomas", "Berg"),
        ("Elena", "Costa"),
        ("Jonas", "Weber"),
        ("Grace", "Okafor"),
        ("Liam", "Doyle"),
        ("Sofia", "Lindqvist"),
        ("Marcus", "Reed"),
        ("Hannah", "Vogel"),
        ("Owen", "Price"),
        ("Isla", "Grant"),
        ("Viktor", "Horvat"),
        ("Nadia", "Rahman"),
        ("Peter", "Jansen"),
        ("Clara", "Moreau"),
        ("Daniel", "Okafor"),
        ("Ruth", "Baker"),
        ("Samuel", "Ortiz"),
        ("Ingrid", "Dahl"),
        ("Felix", "Braun"),
        ("Maya", "Cohen"),
        ("Arthur", "Lowe"),
        ("Julia", "Novak"),
        ("Henry", "Walsh"),
        ("Lucia", "Romano"),
        ("Oscar", "Nilsen"),
        ("Emma", "Hughes"),
        ("David", "Mensah"),
    ),
    positions=("CEO", "Head of operations", "Purchasing manager", "Finance director", "IT lead"),
    products=(
        "Annual licence",
        "Pilot project",
        "Support contract",
        "Onboarding package",
        "Data migration",
        "Training programme",
        "Integration",
        "Renewal",
    ),
    tasks=(
        "Call back",
        "Send proposal",
        "Prepare contract",
        "Schedule demo",
        "Check payment",
        "Collect requirements",
    ),
    notes=(
        "Prefers email over calls.",
        "Budget is approved for this quarter.",
        "Asked for a reference from the same industry.",
        "Decision goes through the board.",
        "Wants to start with one office.",
        "Compares us with two other vendors.",
    ),
    phone="+44 7700 900{:03d}",
)

_RU = Texts(
    companies=(
        ("Северный путь Логистика", "Логистика", "Мурманск"),
        ("Северный путь Продукты", "Пищевое производство", "Вологда"),
        ("Дубов и партнёры", "Юридические услуги", "Казань"),
        ("Клиника «Ясный день»", "Медицина", "Самара"),
        ("Бастион Охрана", "Безопасность", "Тула"),
        ("Ивановский текстиль", "Производство", "Иваново"),
        ("Восточные ворота", "Недвижимость", "Казань"),
        ("Кухни «Укроп»", "Пищевое производство", "Рязань"),
        ("Гранит Инструмент", "Производство", "Челябинск"),
        ("Отели «Гавань»", "Гостиницы", "Самара"),
        ("Железный мост", "Логистика", "Челябинск"),
        ("Школа «Можжевельник»", "Образование", "Вологда"),
        ("Кречет Авиа", "Авиация", "Тула"),
        ("Медиа «Шпорник»", "Медиа", "Москва"),
        ("Меридиан Стоматология", "Медицина", "Москва"),
        ("Бумага «Осока»", "Производство", "Иваново"),
        ("Фермы «Садовый ряд»", "Сельское хозяйство", "Рязань"),
        ("Прибой Моторс", "Автомобили", "Тольятти"),
        ("Квилон Софт", "Разработка", "Москва"),
        ("Красный камень", "Добыча", "Кемерово"),
        ("Солёный берег Энерго", "Энергетика", "Кемерово"),
        ("Приливная верфь", "Логистика", "Мурманск"),
        ("Студия «Умбра»", "Медиа", "Самара"),
        ("Горизонт Оптика", "Производство", "Тольятти"),
    ),
    people=(
        ("Анна", "Кузнецова"),
        ("Мария", "Кузнецова"),
        ("Полина", "Нарышкина"),
        ("Тимур", "Бергер"),
        ("Елена", "Костина"),
        ("Юрий", "Ветров"),
        ("Галина", "Окунева"),
        ("Лев", "Дольский"),
        ("София", "Линдина"),
        ("Марк", "Рудин"),
        ("Жанна", "Фогель"),
        ("Олег", "Прудников"),
        ("Инна", "Гранина"),
        ("Виктор", "Хорват"),
        ("Надежда", "Рахимова"),
        ("Пётр", "Янсен"),
        ("Клара", "Морозова"),
        ("Данила", "Окунев"),
        ("Рита", "Бакланова"),
        ("Семён", "Орлов"),
        ("Ирина", "Далина"),
        ("Феликс", "Браун"),
        ("Майя", "Коган"),
        ("Артур", "Лоев"),
        ("Юлия", "Новикова"),
        ("Глеб", "Вельский"),
        ("Лидия", "Романова"),
        ("Остап", "Нилов"),
        ("Эмма", "Гусева"),
        ("Давид", "Меньшов"),
    ),
    positions=(
        "Генеральный директор",
        "Операционный директор",
        "Менеджер по закупкам",
        "Финансовый директор",
        "Руководитель ИТ",
    ),
    products=(
        "Годовая лицензия",
        "Пилотный проект",
        "Договор поддержки",
        "Пакет внедрения",
        "Перенос данных",
        "Программа обучения",
        "Интеграция",
        "Продление",
    ),
    tasks=(
        "Перезвонить",
        "Отправить предложение",
        "Подготовить договор",
        "Назначить демонстрацию",
        "Проверить оплату",
        "Собрать требования",
    ),
    notes=(
        "Предпочитает почту звонкам.",
        "Бюджет на квартал согласован.",
        "Просит отзыв от компании из той же отрасли.",
        "Решение принимает совет директоров.",
        "Хочет начать с одного офиса.",
        "Сравнивает нас с двумя другими поставщиками.",
    ),
    phone="+7 900 000-0{:03d}",
)

TEXTS: dict[Locale, Texts] = {"en": _EN, "ru": _RU}

_STAGES = ("lead", "qualified", "proposal", "negotiation", "won", "lost")
_LATIN = str.maketrans(
    dict(
        zip(
            "абвгдеёжзийклмнопрстуфхцчшщъыьэюя",
            "a b v g d e e zh z i i k l m n o p r s t u f kh ts ch sh sch - y - e yu ya".replace(
                "-", ""
            ).split(" "),
            strict=True,
        )
    )
)


async def _insert(conn: Conn, table: str, rows: list[dict[str, Any]]) -> list[int]:
    columns = list(rows[0])
    names = ", ".join(columns)
    slots = ", ".join(f"%({column})s" for column in columns)
    query = f"INSERT INTO crm.{table} ({names}) VALUES ({slots}) RETURNING id"  # noqa: S608
    ids: list[int] = []
    async with conn.cursor() as cur:
        await cur.executemany(query.encode(), rows, returning=True)
        async for result in cur.results():
            row = await result.fetchone()
            assert row is not None
            ids.append(row["id"])
    return ids


async def fill(conn: Conn, tenant_id: UUID, *, today: dt.date, locale: Locale = "en") -> None:
    texts = TEXTS[locale]
    rng = random.Random(20260728)  # noqa: S311 - synthetic data, not a secret
    day = dt.timedelta(days=1)

    companies = await _insert(
        conn,
        "companies",
        [
            {"tenant_id": tenant_id, "name": name, "industry": industry, "city": city}
            for name, industry, city in texts.companies
        ],
    )

    contact_rows = []
    for i, (first, last) in enumerate(texts.people):
        login = f"{first}.{last}".lower().translate(_LATIN)
        contact_rows.append(
            {
                "tenant_id": tenant_id,
                # The two Smiths (Kuznetsovas) come first and work at different companies.
                "company_id": companies[i % len(companies)],
                "first_name": first,
                "last_name": last,
                "position": texts.positions[i % len(texts.positions)],
                "email": f"{login}@example.com",
                "phone": texts.phone.format(100 + i),
            }
        )
    contacts = await _insert(conn, "contacts", contact_rows)

    deal_rows = []
    for i in range(40):
        company = i % len(companies)
        stage = _STAGES[rng.choices(range(6), weights=(5, 5, 5, 4, 3, 2))[0]]
        closed = stage in ("won", "lost")
        offset = -rng.randint(5, 60) if closed else rng.randint(-10, 75)
        deal_rows.append(
            {
                "tenant_id": tenant_id,
                "company_id": companies[company],
                "contact_id": contacts[company],
                "title": f"{texts.products[i % len(texts.products)]} {i + 1:02d}",
                "amount": rng.randrange(20, 600) * 100,
                "stage": stage,
                "close_date": today + offset * day,
            }
        )
    deals = await _insert(conn, "deals", deal_rows)

    task_rows = []
    for i, row in enumerate(deal_rows):
        if row["stage"] in ("won", "lost") or i % 3 == 2:
            continue  # every third open deal has no task
        for _ in range(1 + (i % 4 == 0)):
            done = rng.random() < 0.2
            task_rows.append(
                {
                    "tenant_id": tenant_id,
                    "deal_id": deals[i],
                    "contact_id": None,
                    "title": rng.choice(texts.tasks),
                    "due_date": today + rng.randint(-12, 25) * day,
                    "done": done,
                }
            )
    for i in range(4, 28, 4):
        task_rows.append(
            {
                "tenant_id": tenant_id,
                "deal_id": None,
                "contact_id": contacts[i],
                "title": rng.choice(texts.tasks),
                "due_date": today + rng.randint(-6, 20) * day,
                "done": False,
            }
        )
    await _insert(conn, "tasks", task_rows)

    note_rows = []
    for i in range(30):
        parent = {"company_id": None, "contact_id": None, "deal_id": None}
        if i % 3 == 0:
            parent["company_id"] = companies[i % len(companies)]  # type: ignore[assignment]
        elif i % 3 == 1:
            parent["contact_id"] = contacts[i]  # type: ignore[assignment]
        else:
            parent["deal_id"] = deals[i]  # type: ignore[assignment]
        note_rows.append({"tenant_id": tenant_id, **parent, "body": rng.choice(texts.notes)})
    await _insert(conn, "notes", note_rows)
