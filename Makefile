PYTHON ?= python3

.PHONY: check test

check:
	$(PYTHON) -m py_compile anki_connect_client.py runtime_support.py wechat_album_to_csv.py wechat_study_reminder.py wechat_to_anki.py

test:
	$(PYTHON) -m unittest discover -s tests -p 'test_*.py'
