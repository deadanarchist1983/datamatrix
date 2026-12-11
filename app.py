"""Entry point for the Windows application and packaged self-test."""
import sys



if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--self-test":
        from desktop_backend import run_self_test

        run_self_test(sys.argv[2])
    else:
        from qt_app import main

        sys.exit(main())
