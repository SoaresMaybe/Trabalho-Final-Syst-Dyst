FROM golang:1.25-alpine AS build
WORKDIR /src
COPY go.mod go.sum ./
RUN go mod download
COPY main.go ./
RUN CGO_ENABLED=0 go build -o /catalogo .

FROM scratch
WORKDIR /app
COPY --from=build /catalogo /app/catalogo
COPY data ./data
USER 65532:65532
EXPOSE 8081
ENTRYPOINT ["/app/catalogo"]
