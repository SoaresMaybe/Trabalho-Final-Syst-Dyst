FROM eclipse-temurin:27-jdk AS build
WORKDIR /src
COPY .mvn .mvn
COPY mvnw pom.xml ./
RUN sh mvnw -B -ntp dependency:go-offline
COPY src src
RUN sh mvnw -B -ntp verify

FROM eclipse-temurin:27-jre
WORKDIR /app
COPY --from=build /src/target/pedidos-*.jar pedidos.jar
USER 10001
EXPOSE 8082
ENTRYPOINT ["java", "-jar", "/app/pedidos.jar"]
