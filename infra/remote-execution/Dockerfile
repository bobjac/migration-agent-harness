# Trusted seed sources ONLY. Never copy the agent candidate into a build context.
ARG JAVA8_IMAGE=maven:3.9.9-eclipse-temurin-8
ARG JAVA17_IMAGE=maven:3.9.9-eclipse-temurin-17
FROM ${JAVA8_IMAGE} AS olddeps
WORKDIR /seed
COPY original/ /seed/
RUN mvn -B -ntp -Dmaven.repo.local=/opt/m2 package
FROM ${JAVA17_IMAGE} AS newdeps
COPY --from=olddeps /opt/m2/ /opt/m2/
WORKDIR /seed
COPY control/ /seed/
RUN mvn -B -ntp -Dmaven.repo.local=/opt/m2 package
FROM ${JAVA17_IMAGE} AS executor
RUN apt-get update && apt-get install -y --no-install-recommends python3 && rm -rf /var/lib/apt/lists/*
COPY --from=olddeps /opt/java/openjdk/ /opt/jdk8/
COPY --from=newdeps /opt/m2/ /opt/m2/
COPY worker.py /opt/executor/worker.py
RUN test ! -e /seed && /opt/jdk8/bin/java -version && /opt/java/openjdk/bin/java -version && \
    chmod -R a+rX /opt/m2 /opt/executor && mkdir -p /work && chown 65534:65534 /work
USER 65534:65534
WORKDIR /work
EXPOSE 8080
ENTRYPOINT ["python3","-I","-B","/opt/executor/worker.py"]
