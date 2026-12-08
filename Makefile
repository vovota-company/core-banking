PY ?= python

.PHONY: install migrate run test seed admin reset

install:
	$(PY) -m pip install -r requirements/local.txt

migrate:
	$(PY) manage.py migrate

run:
	$(PY) manage.py runserver

test:
	$(PY) manage.py test core_apps

seed:           # development only: branches, one staff user per role, two demo customers
	$(PY) manage.py seed_demo

admin:          # first system administrator
	$(PY) manage.py create_staff admin@marov.test --role system_admin --branch HO

reset:
	rm -f db.sqlite3 db.sqlite3-shm db.sqlite3-wal
	$(MAKE) migrate
