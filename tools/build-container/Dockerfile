# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later
# Clean Ubuntu 24.04 with what a stock desktop install already has (no Python, no uv, no Hermes).
FROM ubuntu:24.04
ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update -qq && apt-get install -y -qq --no-install-recommends \
      git curl ca-certificates xz-utils libatomic1 procps cron sqlite3 tzdata less \
    && rm -rf /var/lib/apt/lists/* \
    && ln -sf /usr/share/zoneinfo/Etc/UTC /etc/localtime \
    && useradd -m -s /bin/bash tester
USER tester
WORKDIR /home/tester
CMD ["sleep", "infinity"]
