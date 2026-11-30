"""Deterministic demo seed generator. Run: python3 generate_seed.py -> seed.sql"""
import random, datetime, pathlib
rng = random.Random(42)
out = []
regions = ["north","south","east","west","central"]
segments = ["consumer","small_business","enterprise"]
cats = {"furniture":(80,900,40,500),"electronics":(30,1200,15,700),"apparel":(15,180,6,90),"grocery":(5,80,2,40)}
base = datetime.datetime(2025,1,1)
customers=[]
for i in range(1,61):
    created = base + datetime.timedelta(days=rng.randrange(0,300))
    customers.append(i)
    out.append(f"INSERT INTO customers VALUES ({i},'First{i}','Last{i}','user{i}@example.com','{rng.choice(segments)}','{rng.choice(regions)}','{created:%Y-%m-%d %H:%M:%S}');")
pid=0; products=[]
for cat,(plo,phi,clo,chi) in cats.items():
    for j in range(5):
        pid+=1; products.append((pid,cat))
        out.append(f"INSERT INTO products VALUES ({pid},'{cat.title()} Item {j+1}','{cat}',{rng.uniform(clo,chi):.2f});")
oid=iid=payid=0
for day in range(330):
    d = base + datetime.timedelta(days=day)
    for _ in range(rng.randrange(0,4)):
        oid+=1; cust=rng.choice(customers)
        status = rng.choices(["completed","cancelled","pending"], weights=[88,7,5])[0]
        out.append(f"INSERT INTO orders VALUES ({oid},{cust},'{status}','{d:%Y-%m-%d %H:%M:%S}');")
        total=0.0
        for _ in range(rng.randrange(1,4)):
            iid+=1; prod,cat = rng.choice(products)
            qty=rng.randrange(1,5); price=rng.uniform(cats[cat][0],cats[cat][1]); total+=qty*price
            out.append(f"INSERT INTO order_items VALUES ({iid},{oid},{prod},{qty},{price:.2f});")
        if status=="completed":
            payid+=1; refunded = rng.random()<0.06
            out.append(f"INSERT INTO payments VALUES ({payid},{oid},{total:.2f},'succeeded',{str(refunded).upper()},'{d:%Y-%m-%d %H:%M:%S}');")
        elif rng.random()<0.3:
            payid+=1
            out.append(f"INSERT INTO payments VALUES ({payid},{oid},{total:.2f},'failed',FALSE,'{d:%Y-%m-%d %H:%M:%S}');")
pathlib.Path(__file__).with_name("seed.sql").write_text("\n".join(out)+"\n")
print(f"seed.sql written: {oid} orders, {payid} payments, {iid} items")
