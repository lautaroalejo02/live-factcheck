.PHONY: test build clip-test

test:
	cd backend && python3 -m pytest

build:
	cd extension && npm install && npx tsc --noEmit && npm run build

# Offline clip tool. Needs the backend venv with clip installed (see clip/README.md).
clip-test:
	cd clip && ../backend/.venv/bin/python -m pytest
