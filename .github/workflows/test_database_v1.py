import tempfile, unittest, sqlite3
from pathlib import Path
from tilbudsjeger_database_v1 import connect

class DatabaseTests(unittest.TestCase):
    def test_schema_and_history(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'tilbudsjeger_v1.sqlite3'
            db=connect(p)
            with db:
                db.execute("INSERT INTO stores(name,region) VALUES('Extra','ØST')")
                db.execute("INSERT INTO products(name,package_amount,package_unit) VALUES('Kaffe','250','g'),('Kaffe','500','g')")
                db.execute("INSERT INTO source_records(source,external_key,payload,captured_at) VALUES('vision','page1','{}','2026-12-02')")
                db.execute("INSERT INTO product_aliases(product_id,namespace,alias) VALUES(1,'verified','coffee250')")
                sql="INSERT INTO observations(product_id,store_id,source_id,price_ore,basis,member_required,valid_from,valid_to,observed_at) VALUES(?,?,?,?,?,?,?,?,?)"
                row=(1,1,1,3990,'package',0,'2026-11-30','2026-12-06','2026-12-02')
                db.execute(sql,row)
                with self.assertRaises(sqlite3.IntegrityError): db.execute(sql,row)
                db.execute(sql,(2,*row[1:]))
                db.execute(sql,(*row[:5],1,*row[6:]))
                with self.assertRaises(sqlite3.IntegrityError): db.execute(sql,(999,*row[1:]))
                db.execute("UPDATE products SET category='Drikkevarer' WHERE id=1")
            db.close()
            db=connect(p)
            self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0],1)
            self.assertEqual(db.execute('SELECT count(*) FROM observations').fetchone()[0],3)
            self.assertEqual(db.execute('PRAGMA integrity_check').fetchone()[0],'ok')
            self.assertEqual(db.execute('PRAGMA foreign_key_check').fetchall(),[])
            db.close()
    def test_legacy_guard(self):
        with self.assertRaises(ValueError): connect('offers.sqlite3')
    def test_future_version(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'future.db'; db=sqlite3.connect(p); db.execute('PRAGMA user_version=99'); db.close()
            with self.assertRaises(ValueError): connect(p)

if __name__=='__main__': unittest.main(verbosity=2)
