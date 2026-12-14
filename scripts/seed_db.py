"""Fill the swaad database with deterministic synthetic data (SPEC section 4).

Run from the project root:   uv run python -m scripts.seed_db

It drops and recreates our 7 tables (never the database), so running it again
gives the same data. Only the timestamps move, because they are relative to "now".
"""

import random
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from swaad.db.models import (
    Base,
    Customer,
    Handoff,
    Order,
    OrderItem,
    Refund,
    Restaurant,
    Rider,
)
from swaad.db.session import get_engine, get_session

# --- Sizes and fixed facts -------------------------------------------------

SEED = 42
NUM_CUSTOMERS = 200
NUM_RESTAURANTS = 30
NUM_RIDERS = 40
NUM_ORDERS = 1000
NUM_INSTAMART = 200
NUM_HEAVY_CUSTOMERS = 5
NUM_BIG_ORDERS = 3
PREMIUM_SHARE = 0.2  # about 20% of customers are premium

BIG_SUBTOTAL_MIN_PAISE = 120_000  # Rs 1,200
BIG_SUBTOTAL_MAX_PAISE = 180_000  # Rs 1,800
# Every other order: subtotal at most Rs 950 (+ max Rs 49 fee = under Rs 1,000)
NORMAL_SUBTOTAL_MAX_PAISE = 95_000

# The planted order the evals use (SPEC section 15, case c001)
KNOWN_ORDER_ID = "O100231"
KNOWN_ORDER_INDEX = 230  # position in the order list: O100001 + 230 = O100231
KNOWN_CUSTOMER_ID = "C0007"

# Finished orders (delivered / cancelled) were placed between 4 hours and 30 days ago
FINISHED_MIN_AGO = 4 * 60  # minutes
FINISHED_MAX_AGO = 30 * 24 * 60  # minutes

# How many orders get each scenario. This is the SPEC's issue mix on 1,000 orders.
SCENARIO_COUNTS: dict[str, int] = {
    "on_time": 495,
    "late_15_30": 150,
    "late_30_plus": 100,  # includes the planted order O100231 and the 3 big orders
    "missing_item": 50,
    "wrong_item": 30,
    "cancelled": 80,
    "out_for_delivery": 50,
    "preparing": 30,
    "accepted": 5,
    "placed": 10,
}
assert sum(SCENARIO_COUNTS.values()) == NUM_ORDERS, "scenario counts must sum to 1000"

# Order status for each scenario
SCENARIO_STATUS: dict[str, str] = {
    "on_time": "delivered",
    "late_15_30": "delivered",
    "late_30_plus": "delivered",
    "missing_item": "delivered",
    "wrong_item": "delivered",
    "cancelled": "cancelled",
    "out_for_delivery": "out_for_delivery",
    "preparing": "preparing",
    "accepted": "accepted",
    "placed": "placed",
}

# Delivered scenarios: delivered_at - promised_at, in whole minutes (low, high)
DELAY_MINUTES: dict[str, tuple[int, int]] = {
    "on_time": (-10, 10),
    "late_15_30": (16, 30),
    "late_30_plus": (31, 90),
    "missing_item": (-10, 10),
    "wrong_item": (-10, 10),
}

# Active scenarios: how many minutes ago the order was placed (low, high)
ACTIVE_MINUTES_AGO: dict[str, tuple[int, int]] = {
    "placed": (0, 3),
    "accepted": (2, 5),
    "preparing": (5, 20),
    "out_for_delivery": (20, 50),
}

# Scenarios that can be refunded for the heavy-refund customers
REFUNDABLE_SCENARIOS: tuple[str, ...] = (
    "late_15_30",
    "late_30_plus",
    "missing_item",
    "wrong_item",
)

# --- Hand-written lists (no Faker) ----------------------------------------

CITIES: list[str] = ["Gurgaon", "Delhi", "Bengaluru", "Mumbai", "Pune"]

# Rough city centres (lat, lng) for rider locations
CITY_CENTRES: dict[str, tuple[float, float]] = {
    "Gurgaon": (28.4595, 77.0266),
    "Delhi": (28.6139, 77.2090),
    "Bengaluru": (12.9716, 77.5946),
    "Mumbai": (19.0760, 72.8777),
    "Pune": (18.5204, 73.8567),
}

FIRST_NAMES: list[str] = [
    "Aarav", "Aditi", "Akash", "Ananya", "Arjun", "Diya", "Farhan", "Gauri",
    "Harsh", "Ishita", "Kabir", "Kavya", "Manish", "Meera", "Nikhil", "Neha",
    "Pranav", "Priya", "Rahul", "Riya", "Rohan", "Sana", "Siddharth", "Sneha",
    "Tanvi", "Varun", "Vikram", "Yash", "Zoya", "Ayesha",
]  # fmt: skip
LAST_NAMES: list[str] = [
    "Sharma", "Verma", "Gupta", "Iyer", "Reddy", "Nair", "Patel", "Shah",
    "Mehta", "Khan", "Singh", "Kapoor", "Joshi", "Desai", "Rao", "Chatterjee",
    "Banerjee", "Menon", "Kulkarni", "Malhotra",
]  # fmt: skip

# 30 restaurants in 6 blocks of 5, one block per cuisine. Restaurant i goes to
# CITIES[i % 5], so every city gets exactly one restaurant of each cuisine.
RESTAURANTS: list[tuple[str, str]] = [
    ("Punjab Da Dhaba", "North Indian"),
    ("Delhi Darbar Rasoi", "North Indian"),
    ("Amritsari Kulcha House", "North Indian"),
    ("Shahi Rasoi", "North Indian"),
    ("Lahori Gate Kitchen", "North Indian"),
    ("Udupi Sagar", "South Indian"),
    ("Dosa Junction", "South Indian"),
    ("Madras Tiffin Room", "South Indian"),
    ("Chettinad Spice", "South Indian"),
    ("Idli Factory", "South Indian"),
    ("Wok This Way", "Chinese"),
    ("Dragon Bowl", "Chinese"),
    ("Chopsticks Express", "Chinese"),
    ("Szechuan Street", "Chinese"),
    ("Golden Wok", "Chinese"),
    ("Nawab's Biryani", "Biryani"),
    ("Hyderabadi Handi", "Biryani"),
    ("Royal Dum Kitchen", "Biryani"),
    ("Lucknowi Degh", "Biryani"),
    ("Biryani Bazaar", "Biryani"),
    ("Slice of Napoli", "Pizza"),
    ("Crusty Corner", "Pizza"),
    ("Pizza Patio", "Pizza"),
    ("Stone Oven Co.", "Pizza"),
    ("Cheesy Crust", "Pizza"),
    ("Chaat Chowk", "Street Food"),
    ("Vada Pav Express", "Street Food"),
    ("Pav Bhaji Point", "Street Food"),
    ("Golgappa Gali", "Street Food"),
    ("Momo Mania", "Street Food"),
]

# (dish name, price in whole rupees)
DISHES_BY_CUISINE: dict[str, list[tuple[str, int]]] = {
    "North Indian": [
        ("Paneer Butter Masala", 140), ("Butter Naan", 40), ("Dal Makhani", 180),
        ("Chole Bhature", 150), ("Butter Chicken", 320), ("Jeera Rice", 120),
        ("Rajma Chawal", 160),
    ],
    "South Indian": [
        ("Masala Dosa", 110), ("Idli Sambar", 80), ("Medu Vada", 90),
        ("Rava Dosa", 130), ("Uttapam", 120), ("Filter Coffee", 50),
    ],
    "Chinese": [
        ("Veg Hakka Noodles", 160), ("Chilli Paneer", 220), ("Veg Manchurian", 190),
        ("Chicken Fried Rice", 210), ("Spring Rolls", 150), ("Chilli Chicken", 260),
    ],
    "Biryani": [
        ("Chicken Dum Biryani", 280), ("Mutton Biryani", 350), ("Veg Biryani", 200),
        ("Paneer Tikka Biryani", 240), ("Raita", 60), ("Mirchi ka Salan", 90),
    ],
    "Pizza": [
        ("Margherita Pizza", 250), ("Farmhouse Pizza", 330), ("Garlic Bread", 130),
        ("Paneer Tikka Pizza", 340), ("Choco Lava Cake", 110), ("Pasta Arrabbiata", 230),
    ],
    "Street Food": [
        ("Pav Bhaji", 140), ("Vada Pav", 60), ("Pani Puri", 80),
        ("Aloo Tikki Chaat", 100), ("Veg Momos", 120), ("Dahi Puri", 90),
    ],
}  # fmt: skip

GROCERY_ITEMS: list[tuple[str, int]] = [
    ("Toned Milk 1L", 68), ("Brown Bread", 50), ("Eggs (12)", 90),
    ("Basmati Rice 1kg", 140), ("Toor Dal 1kg", 160), ("Whole Wheat Atta 5kg", 280),
    ("Onions 1kg", 40), ("Tomatoes 1kg", 35), ("Bananas (6)", 50),
    ("Paneer 200g", 95), ("Curd 400g", 45), ("Butter 100g", 60),
    ("Instant Noodles 4-pack", 56), ("Tea 250g", 150), ("Instant Coffee 100g", 220),
    ("Sugar 1kg", 48), ("Sunflower Oil 1L", 180), ("Detergent 1kg", 120),
    ("Toothpaste", 80), ("Glucose Biscuits", 30), ("Potato Chips", 20),
    ("Cold Drink 750ml", 40), ("Apples 1kg", 220), ("Ghee 500ml", 300),
]  # fmt: skip


# --- Data containers -------------------------------------------------------


@dataclass
class OrderPlan:
    """What one order should look like, decided before the Order is built."""

    customer: Customer
    scenario: str  # a key of SCENARIO_COUNTS
    service: str = "food"
    gets_refund: bool = False  # True for a heavy-refund customer's refunded order
    big: bool = False  # True for the 3 big late orders (subtotal Rs 1,200+)


@dataclass
class SeedData:
    """Everything the script will write, built in memory first."""

    customers: list[Customer]
    restaurants: list[Restaurant]
    riders: list[Rider]
    orders: list[Order]  # each Order carries its items in order.items
    refunds: list[Refund]
    heavy_customer_ids: list[str]

    @property
    def items(self) -> list[OrderItem]:
        """All order items, flattened from every order."""
        return [item for order in self.orders for item in order.items]


# --- Small helpers ---------------------------------------------------------


def random_phone() -> str:
    """A 10-digit Indian mobile number starting with 7, 8 or 9."""
    return random.choice("789") + "".join(random.choices("0123456789", k=9))


def pick_payment_method() -> str:
    """UPI 50%, card 20%, COD 15%, wallet 15%."""
    return random.choices(["upi", "card", "cod", "wallet"], weights=[50, 20, 15, 15])[0]


def delivery_fee(service: str, subtotal_paise: int, is_premium: bool) -> int:
    """Delivery fee in paise. Premium pays nothing."""
    if is_premium:
        return 0
    if service == "food":
        return random.randint(25, 49) * 100
    # Instamart: Rs 30 below Rs 199, otherwise free
    return 3000 if subtotal_paise < 19_900 else 0


# --- Builders --------------------------------------------------------------


def make_customers(now: datetime) -> list[Customer]:
    """200 customers C0001..C0200 spread over the 5 cities."""
    customers: list[Customer] = []
    for n in range(1, NUM_CUSTOMERS + 1):
        first = random.choice(FIRST_NAMES)
        last = random.choice(LAST_NAMES)
        customers.append(
            Customer(
                id=f"C{n:04d}",
                name=f"{first} {last}",
                phone=random_phone(),
                email=f"{first}.{last}{n}@example.com".lower(),  # example.com = fake domain
                city=random.choice(CITIES),
                is_premium=random.random() < PREMIUM_SHARE,
                created_at=now - timedelta(days=random.randint(60, 700)),
            )
        )
    # The planted order O100231 needs a non-premium customer (wallet refund)
    customers[6].is_premium = False  # customers[6] is C0007
    return customers


def make_restaurants() -> list[Restaurant]:
    """30 restaurants, 6 per city, one of each cuisine per city."""
    return [
        Restaurant(
            id=f"R{n + 1:03d}",
            name=name,
            city=CITIES[n % len(CITIES)],
            cuisine=cuisine,
            avg_prep_minutes=random.randint(15, 35),
        )
        for n, (name, cuisine) in enumerate(RESTAURANTS)
    ]


def make_riders() -> list[Rider]:
    """40 riders, 8 per city, placed near the city centre."""
    riders: list[Rider] = []
    for n in range(NUM_RIDERS):
        city = CITIES[n % len(CITIES)]
        lat, lng = CITY_CENTRES[city]
        riders.append(
            Rider(
                id=f"D{n + 1:03d}",
                name=f"{random.choice(FIRST_NAMES)} {random.choice(LAST_NAMES)}",
                phone=random_phone(),
                city=city,
                # up to about 5 km away from the centre
                current_lat=round(lat + random.uniform(-0.05, 0.05), 6),
                current_lng=round(lng + random.uniform(-0.05, 0.05), 6),
            )
        )
    return riders


def pick_heavy_customers(customers: list[Customer]) -> list[Customer]:
    """5 non-premium customers (never C0007) who will get 4-6 refunds each."""
    candidates = [
        c for c in customers if not c.is_premium and c.id != KNOWN_CUSTOMER_ID
    ]
    return random.sample(candidates, NUM_HEAVY_CUSTOMERS)


def build_scenarios() -> list[str]:
    """One scenario label per order, with the exact counts from SCENARIO_COUNTS."""
    scenarios: list[str] = []
    for name, count in SCENARIO_COUNTS.items():
        scenarios.extend([name] * count)
    return scenarios


def plan_orders(
    customers: list[Customer], heavy: list[Customer]
) -> list[OrderPlan]:
    """Plan the 999 random orders (O100231 is planted later)."""
    pool = build_scenarios()
    pool.remove("late_30_plus")  # held back for the planted order O100231

    plans: list[OrderPlan] = []

    # Heavy-refund customers first: 4-6 refundable orders + 1-2 normal ones each
    for customer in heavy:
        for _ in range(random.randint(4, 6)):
            scenario = random.choice(REFUNDABLE_SCENARIOS)
            pool.remove(scenario)  # take it out of the pool so totals stay exact
            plans.append(OrderPlan(customer, scenario, gets_refund=True))
        for _ in range(random.randint(1, 2)):
            pool.remove("on_time")
            plans.append(OrderPlan(customer, "on_time"))

    # Every other scenario goes to a random non-heavy customer
    others = [c for c in customers if c not in heavy]
    for scenario in pool:
        plans.append(OrderPlan(random.choice(others), scenario))

    random.shuffle(plans)

    # 3 big orders: late by more than 30 min, food, not a heavy-refund order
    big_candidates = [
        p for p in plans if p.scenario == "late_30_plus" and not p.gets_refund
    ]
    for plan in random.sample(big_candidates, NUM_BIG_ORDERS):
        plan.big = True

    # Exactly 200 Instamart orders (big orders stay food)
    instamart_candidates = [p for p in plans if not p.big]
    for plan in random.sample(instamart_candidates, NUM_INSTAMART):
        plan.service = "instamart"

    return plans


def make_big_order_items(menu: list[tuple[str, int]]) -> list[OrderItem]:
    """3 dishes, then add one more of a dish until the subtotal reaches Rs 1,200.

    Each step adds at most Rs 350, so the result lands between Rs 1,200 and 1,550.
    """
    picks = random.sample(menu, 3)
    items = [
        OrderItem(name=name, qty=1, unit_price_paise=price * 100, status="ok")
        for name, price in picks
    ]
    while sum(i.qty * i.unit_price_paise for i in items) < BIG_SUBTOTAL_MIN_PAISE:
        random.choice(items).qty += 1
    return items


def trim_to_cap(items: list[OrderItem]) -> None:
    """Shrink a normal order until its subtotal is at most Rs 950.

    The highest delivery fee is Rs 49, so the total stays under Rs 1,000.
    First lower quantities, then drop the most expensive item. Any 2 items at
    qty 1 cost at most Rs 700, so an order never drops below 2 items this way
    (missing / wrong orders need 2). No random calls here, so the rest of the
    seeded data does not shift.
    """
    while sum(i.qty * i.unit_price_paise for i in items) > NORMAL_SUBTOTAL_MAX_PAISE:
        multi = [i for i in items if i.qty > 1]
        if multi:
            max(multi, key=lambda i: i.unit_price_paise).qty -= 1
        else:
            items.remove(max(items, key=lambda i: i.unit_price_paise))


def make_order_items(plan: OrderPlan, restaurant: Restaurant | None) -> list[OrderItem]:
    """Items for one order. Missing / wrong orders get exactly one bad item."""
    is_food = restaurant is not None
    menu = DISHES_BY_CUISINE[restaurant.cuisine] if restaurant else GROCERY_ITEMS

    if plan.big:
        return make_big_order_items(menu)

    max_qty = 2 if is_food else 3
    if plan.gets_refund:
        # Small orders, so every seeded refund stays at or under Rs 500
        count, max_qty = 2, 1
    elif plan.scenario in ("missing_item", "wrong_item"):
        count = random.randint(2, 4 if is_food else 6)  # at least 2 items
    else:
        count = random.randint(1, 4) if is_food else random.randint(2, 6)

    items = [
        OrderItem(
            name=name,
            qty=random.randint(1, max_qty),
            unit_price_paise=price * 100,  # whole rupees -> paise
            status="ok",
        )
        for name, price in random.sample(menu, count)
    ]
    trim_to_cap(items)  # normal orders stay under Rs 1,000 in total
    if plan.scenario == "missing_item":
        random.choice(items).status = "missing"
    elif plan.scenario == "wrong_item":
        random.choice(items).status = "wrong"
    return items


def make_times(
    scenario: str, now: datetime, restaurant: Restaurant | None
) -> tuple[datetime, datetime, datetime | None, datetime | None]:
    """Return (placed_at, promised_at, delivered_at, cancelled_at) for a scenario."""
    if scenario in ACTIVE_MINUTES_AGO:
        low, high = ACTIVE_MINUTES_AGO[scenario]
    else:
        low, high = FINISHED_MIN_AGO, FINISHED_MAX_AGO
    placed_at = now - timedelta(minutes=random.randint(low, high))

    # Food: kitchen time + ride; Instamart: quick 10-20 minute delivery
    if restaurant is not None:
        promise_minutes = restaurant.avg_prep_minutes + random.randint(15, 25)
    else:
        promise_minutes = random.randint(10, 20)
    promised_at = placed_at + timedelta(minutes=promise_minutes)

    delivered_at: datetime | None = None
    cancelled_at: datetime | None = None
    if scenario in DELAY_MINUTES:
        low, high = DELAY_MINUTES[scenario]
        delivered_at = promised_at + timedelta(minutes=random.randint(low, high))
    elif scenario == "cancelled":
        cancelled_at = placed_at + timedelta(minutes=random.randint(1, 10))
    return placed_at, promised_at, delivered_at, cancelled_at


def make_order(
    plan: OrderPlan,
    now: datetime,
    restaurants_by_city: dict[str, list[Restaurant]],
    riders_by_city: dict[str, list[Rider]],
) -> Order:
    """Build one Order (with its items) from a plan. The id is set later."""
    customer = plan.customer
    city = customer.city
    status = SCENARIO_STATUS[plan.scenario]

    restaurant = None
    if plan.service == "food":
        restaurant = random.choice(restaurants_by_city[city])

    items = make_order_items(plan, restaurant)
    subtotal = sum(i.qty * i.unit_price_paise for i in items)
    fee = delivery_fee(plan.service, subtotal, customer.is_premium)
    placed_at, promised_at, delivered_at, cancelled_at = make_times(
        plan.scenario, now, restaurant
    )

    # Only delivered and out-for-delivery orders have a rider
    rider_id = None
    if status in ("delivered", "out_for_delivery"):
        rider_id = random.choice(riders_by_city[city]).id

    return Order(
        customer_id=customer.id,
        restaurant_id=restaurant.id if restaurant else None,
        rider_id=rider_id,
        service=plan.service,
        status=status,
        subtotal_paise=subtotal,
        delivery_fee_paise=fee,
        total_paise=subtotal + fee,
        payment_method=pick_payment_method(),
        city=city,
        placed_at=placed_at,
        promised_at=promised_at,
        delivered_at=delivered_at,
        cancelled_at=cancelled_at,
        items=items,
    )


def make_known_order(
    customer: Customer,
    now: datetime,
    restaurants_by_city: dict[str, list[Restaurant]],
    riders_by_city: dict[str, list[Rider]],
) -> Order:
    """O100231 for C0007: food, delivered exactly 45 min late, subtotal Rs 220."""
    # Every city has exactly one North Indian restaurant
    restaurant = next(
        r for r in restaurants_by_city[customer.city] if r.cuisine == "North Indian"
    )
    placed_at = now - timedelta(days=2)
    promised_at = placed_at + timedelta(minutes=35)
    delivered_at = promised_at + timedelta(minutes=45)
    items = [
        OrderItem(name="Paneer Butter Masala", qty=1, unit_price_paise=14_000, status="ok"),
        OrderItem(name="Butter Naan", qty=2, unit_price_paise=4_000, status="ok"),
    ]
    subtotal = 22_000  # 1 x 14000 + 2 x 4000
    fee = 3_000
    return Order(
        customer_id=customer.id,
        restaurant_id=restaurant.id,
        rider_id=random.choice(riders_by_city[customer.city]).id,
        service="food",
        status="delivered",
        subtotal_paise=subtotal,
        delivery_fee_paise=fee,
        total_paise=subtotal + fee,
        payment_method="upi",
        city=customer.city,
        placed_at=placed_at,
        promised_at=promised_at,
        delivered_at=delivered_at,
        cancelled_at=None,
        items=items,
    )


def assign_ids(orders: list[Order]) -> None:
    """Number orders O100001.. and items OI0000001.. in list order."""
    item_number = 1
    for index, order in enumerate(orders):
        order.id = f"O{100_001 + index}"
        for item in order.items:
            item.id = f"OI{item_number:07d}"
            item.order_id = order.id
            item_number += 1


def make_heavy_refunds(
    refund_orders: list[tuple[Order, str]],
    customers_by_id: dict[str, Customer],
    now: datetime,
) -> list[Refund]:
    """One approved refund per (order, scenario), using the SPEC section 6 amounts.

    This is only for seeding history. The real rules function is written in v3.
    """
    refunds: list[Refund] = []
    for order, scenario in refund_orders:
        customer = customers_by_id[order.customer_id]
        late_method = "original_payment" if customer.is_premium else "wallet"
        item_id = None

        if scenario == "late_15_30":
            reason, amount, method = "late_delivery", 5_000, late_method  # flat Rs 50
        elif scenario == "late_30_plus":
            reason, amount, method = "late_delivery", order.subtotal_paise // 2, late_method
        else:
            # missing_item / wrong_item: refund the bad item, to original payment
            bad_status = "missing" if scenario == "missing_item" else "wrong"
            bad_item = next(i for i in order.items if i.status == bad_status)
            reason, method = scenario, "original_payment"
            amount = bad_item.qty * bad_item.unit_price_paise
            item_id = bad_item.id

        assert order.delivered_at is not None  # all refundable scenarios are delivered
        created_at = order.delivered_at + timedelta(minutes=random.randint(10, 60))
        refunds.append(
            Refund(
                order_id=order.id,
                customer_id=order.customer_id,
                amount_paise=amount,
                reason=reason,
                item_id=item_id,
                method=method,
                status="approved",
                decided_by="agent",
                created_at=min(created_at, now),  # never in the future
            )
        )
    return refunds


def generate_seed_data(now: datetime) -> SeedData:
    """Build all rows in memory. Same seed -> same data (except times shift with now)."""
    random.seed(SEED)

    customers = make_customers(now)
    restaurants = make_restaurants()
    riders = make_riders()
    # {city: [restaurants in that city]} and the same for riders
    restaurants_by_city = {c: [r for r in restaurants if r.city == c] for c in CITIES}
    riders_by_city = {c: [r for r in riders if r.city == c] for c in CITIES}

    heavy = pick_heavy_customers(customers)
    plans = plan_orders(customers, heavy)

    # 1) The 999 random orders
    orders = [make_order(p, now, restaurants_by_city, riders_by_city) for p in plans]
    refund_orders = [(o, p.scenario) for o, p in zip(orders, plans) if p.gets_refund]

    # 2) Plant the known order so that it gets the id O100231
    known_customer = next(c for c in customers if c.id == KNOWN_CUSTOMER_ID)
    known = make_known_order(known_customer, now, restaurants_by_city, riders_by_city)
    orders.insert(KNOWN_ORDER_INDEX, known)

    # 3) Ids, then refunds (refunds need order and item ids)
    assign_ids(orders)
    assert known.id == KNOWN_ORDER_ID
    customers_by_id = {c.id: c for c in customers}
    refunds = make_heavy_refunds(refund_orders, customers_by_id, now)

    return SeedData(
        customers=customers,
        restaurants=restaurants,
        riders=riders,
        orders=orders,
        refunds=refunds,
        heavy_customer_ids=[c.id for c in heavy],
    )


# --- Database --------------------------------------------------------------


def reset_tables() -> None:
    """Drop and recreate only the 7 tables defined in swaad/db/models.py."""
    engine = get_engine()
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)


def save(session: Session, data: SeedData) -> None:
    """Insert parents before children, then commit once."""
    session.add_all(data.customers)
    session.add_all(data.restaurants)
    session.add_all(data.riders)
    session.flush()  # send these INSERTs now, so orders can point to them
    session.add_all(data.orders)  # each order's items are saved with it
    session.flush()
    session.add_all(data.refunds)
    session.commit()


def rupees(paise: int) -> str:
    """Format paise as rupees, e.g. 22000 -> 'Rs 220.00' (integer maths, no float)."""
    return f"Rs {paise // 100:,}.{paise % 100:02d}"


def count_rows(session: Session, model: type[Base]) -> int:
    """SELECT count(*) FROM <table of model>."""
    return session.scalar(select(func.count()).select_from(model)) or 0


def print_summary(session: Session, now: datetime) -> None:
    """Print counts read back from the database (not from memory)."""
    tables: list[tuple[str, type[Base]]] = [
        ("customers", Customer), ("restaurants", Restaurant), ("riders", Rider),
        ("orders", Order), ("order_items", OrderItem), ("refunds", Refund),
        ("handoffs", Handoff),
    ]  # fmt: skip
    print("Rows:    " + " | ".join(f"{name} {count_rows(session, m)}" for name, m in tables))

    services = session.execute(select(Order.service, func.count()).group_by(Order.service))
    print("Service: " + ", ".join(f"{s} {n}" for s, n in sorted(services)))

    statuses = session.execute(select(Order.status, func.count()).group_by(Order.status))
    print("Status:  " + ", ".join(f"{s} {n}" for s, n in sorted(statuses)))

    # Lateness of delivered orders, in minutes after promised_at
    buckets = {"<=15 min": 0, "15-30 min": 0, ">30 min": 0}
    rows = session.execute(
        select(Order.promised_at, Order.delivered_at).where(Order.status == "delivered")
    )
    for promised_at, delivered_at in rows:
        minutes = (delivered_at - promised_at).total_seconds() / 60
        if minutes <= 15:
            buckets["<=15 min"] += 1
        elif minutes <= 30:
            buckets["15-30 min"] += 1
        else:
            buckets[">30 min"] += 1
    print("Late:    " + ", ".join(f"{k} {v}" for k, v in buckets.items()))

    item_statuses = session.execute(
        select(OrderItem.status, func.count())
        .where(OrderItem.status != "ok")
        .group_by(OrderItem.status)
    )
    print("Items:   " + ", ".join(f"{s} {n}" for s, n in sorted(item_statuses)))

    heavy = session.scalars(
        select(Refund.customer_id)
        .where(Refund.created_at >= now - timedelta(days=30))
        .group_by(Refund.customer_id)
        .having(func.count() > 3)
    ).all()
    print(f"Customers with >3 refunds in 30 days: {len(heavy)} ({', '.join(sorted(heavy))})")

    big = session.scalar(
        select(func.count()).select_from(Order).where(Order.total_paise > 100_000)
    )
    print(f"Orders over Rs 1,000: {big}")

    known = session.get(Order, KNOWN_ORDER_ID)
    if known is None or known.delivered_at is None:
        print(f"{KNOWN_ORDER_ID}: MISSING OR NOT DELIVERED")
        return
    late = int((known.delivered_at - known.promised_at).total_seconds() // 60)
    known_refunds = session.scalar(
        select(func.count()).select_from(Refund).where(Refund.order_id == KNOWN_ORDER_ID)
    )
    print(
        f"{KNOWN_ORDER_ID}: {known.customer_id}, {known.service}, {known.status}, "
        f"{late} min late, subtotal {rupees(known.subtotal_paise)}, refunds {known_refunds}"
    )


def main() -> None:
    now = datetime.now(UTC)  # every timestamp is relative to this moment
    data = generate_seed_data(now)
    reset_tables()
    with get_session() as session:
        save(session, data)
        print_summary(session, now)


if __name__ == "__main__":
    main()
