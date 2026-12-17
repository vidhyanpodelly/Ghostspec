import argparse

from ghostspec.demo import expected_reproduction, reproduce_demo


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify GhostSpec against synthetic fixtures.")
    parser.add_argument("mode", choices=["core"])
    parser.parse_args()

    before, after = reproduce_demo()
    for name, result in (("before.json", before), ("after.json", after)):
        print(f"{name} pytest exit code {result.returncode}")
        for output in (result.stdout, result.stderr):
            if output.strip():
                print(output.rstrip())
    return 0 if expected_reproduction(before, after) else 1


if __name__ == "__main__":
    raise SystemExit(main())
