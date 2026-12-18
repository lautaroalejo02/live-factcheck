.PHONY: test build

test:
	cd backend && python3 -m pytest

build:
	cd extension && npm install && npx tsc --noEmit && npm run build
