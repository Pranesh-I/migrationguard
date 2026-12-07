"""Send ShopSphere heartbeats without running fixture queries."""

from .workload import main

if __name__ == "__main__":
    main(heartbeat=True)
