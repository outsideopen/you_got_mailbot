import logging
import os
import sys
from logging.handlers import RotatingFileHandler


class Log:
    def __init__(self):
        os.makedirs("datalog/logs", exist_ok=True)
        self.logger = logging.getLogger("mailbot.{}".format(id(self)))
        self.logger.setLevel(logging.INFO)
        self.logger.propagate = False
        formatter = logging.Formatter("%(asctime)s %(message)s")
        for handler in (RotatingFileHandler("datalog/logs/mailbot.log",
                                            maxBytes=1024 * 1024, backupCount=3),
                        logging.StreamHandler(sys.stdout)):
            handler.setFormatter(formatter)
            self.logger.addHandler(handler)
        self.printWrite("started MailBot log")

    def printWrite(self, line):
        # Both handlers flush each record, so forced restarts won't hide errors.
        self.logger.info(line)

    def close(self):
        for handler in self.logger.handlers[:]:
            handler.close()
            self.logger.removeHandler(handler)
