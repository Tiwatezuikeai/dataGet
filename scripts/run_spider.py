"""Helper script to run spiders."""

import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from scrapy import cmdline


def run_spider(spider_name: str):
    """Run a spider by name."""
    cmdline.execute(f"scrapy crawl {spider_name}".split())


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Usage: python run_spider.py <spider_name>")
        sys.exit(1)
    run_spider(sys.argv[1])
