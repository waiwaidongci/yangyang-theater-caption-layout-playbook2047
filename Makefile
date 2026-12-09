.PHONY: test demo run review-demo
test:
	python3 -m unittest
demo:
	python3 -m service demo
run:
	python3 -m service serve
review-demo:
	python3 examples/review_batch_demo.py
