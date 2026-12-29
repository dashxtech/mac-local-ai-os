import fcntl
import os
import stat


class AlreadyRunningError(RuntimeError):
    pass


class InstanceLock:

    def __init__(self, path):
        self.path = path
        self.fd = None

    def acquire(self):
        if self.fd is not None:
            raise RuntimeError("Lock already acquired")

        fd = os.open(
            str(self.path),
            os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW,
            0o600
        )

        try:
            info = os.fstat(fd)

            if not stat.S_ISREG(info.st_mode):
                raise RuntimeError("Invalid lock file type")

            if info.st_uid != os.getuid():
                raise RuntimeError("Invalid lock file owner")

            if info.st_nlink != 1:
                raise RuntimeError("Invalid lock file link count")

            try:
                fcntl.flock(
                    fd,
                    fcntl.LOCK_EX | fcntl.LOCK_NB
                )
            except BlockingIOError:
                raise AlreadyRunningError(
                    "Another supervisor instance is running"
                ) from None

            os.fchmod(fd, 0o600)
            os.ftruncate(fd, 0)
            os.lseek(fd, 0, os.SEEK_SET)
            os.write(fd, f"{os.getpid()}\n".encode())
            self.fd = fd

        except BaseException:
            os.close(fd)
            raise

    def release(self):
        if self.fd is not None:
            fd = self.fd
            self.fd = None
            os.close(fd)

    def __enter__(self):
        self.acquire()
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        self.release()
