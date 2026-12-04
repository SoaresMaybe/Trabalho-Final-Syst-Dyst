package main

import (
	"context"
	"encoding/json"
	"errors"
	"log"
	"net/http"
	"os"
	"os/signal"
	"strings"
	"syscall"
	"time"

	"github.com/redis/go-redis/v9"
)

type product struct {
	ID       string `json:"id"`
	Name     string `json:"name"`
	Category string `json:"category"`
	Detail   string `json:"detail"`
	Price    int    `json:"price"`
	Stock    int    `json:"stock"`
}

func stockLevels(ctx context.Context, cache *redis.Client) (map[string]int, error) {
	ctx, cancel := context.WithTimeout(ctx, 2*time.Second)
	defer cancel()
	cached, err := cache.Get(ctx, "estoque:saldos:v1").Bytes()
	if err != nil {
		return nil, err
	}
	var snapshot struct {
		Saldos map[string]int `json:"saldos"`
	}
	if err := json.Unmarshal(cached, &snapshot); err != nil {
		return nil, err
	}
	if snapshot.Saldos == nil {
		return nil, errors.New("cache de estoque sem saldos")
	}
	return snapshot.Saldos, nil
}

func availableProducts(ctx context.Context, cache *redis.Client) ([]product, error) {
	stock, err := stockLevels(ctx, cache)
	if err != nil {
		return nil, err
	}
	var products []product
	data, err := os.ReadFile("data/produtos.json")
	if err == nil {
		err = json.Unmarshal(data, &products)
	}
	if err != nil {
		return nil, err
	}

	available := make([]product, 0, len(products))
	for _, p := range products {
		p.Stock = stock[p.ID]
		if p.Stock > 0 {
			available = append(available, p)
		}
	}
	return available, nil
}

func main() {
	if len(os.Args) == 2 && os.Args[1] == "healthcheck" {
		client := &http.Client{Timeout: 3 * time.Second}
		resp, err := client.Get("http://127.0.0.1:8081/health")
		if err != nil {
			log.Fatal(err)
		}
		resp.Body.Close()
		if resp.StatusCode != http.StatusOK {
			log.Fatal(resp.Status)
		}
		return
	}
	if err := run(); err != nil {
		log.Fatal(err)
	}
}

func run() error {
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()
	addr := os.Getenv("REDIS_ADDR")
	if arquivo := os.Getenv("REDIS_ADDR_FILE"); addr == "" && arquivo != "" {
		dados, err := os.ReadFile(arquivo)
		if err != nil {
			return err
		}
		addr = strings.TrimSpace(string(dados))
	}
	if addr == "" {
		addr = "localhost:6379"
	}
	cache := redis.NewClient(&redis.Options{Addr: addr})
	defer cache.Close()
	mux := http.NewServeMux()
	servir := func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Cache-Control", "no-store")
		produtos, err := availableProducts(r.Context(), cache)
		if err != nil {
			log.Printf("carregar catálogo: %v", err)
			http.Error(w, "Catálogo indisponível", http.StatusServiceUnavailable)
			return
		}
		w.Header().Set("Content-Type", "application/json")
		if r.URL.Path == "/health" {
			json.NewEncoder(w).Encode(map[string]string{"status": "UP"})
			return
		}
		json.NewEncoder(w).Encode(produtos)
	}
	mux.HandleFunc("GET /produtos", servir)
	mux.HandleFunc("GET /health", servir)
	server := &http.Server{
		Addr:              ":8081",
		Handler:           mux,
		ReadHeaderTimeout: 5 * time.Second,
	}
	defer server.Close()
	serveErr := make(chan error, 1)
	go func() { serveErr <- server.ListenAndServe() }()
	select {
	case err := <-serveErr:
		return err
	case <-ctx.Done():
		shutdownCtx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
		defer cancel()
		return server.Shutdown(shutdownCtx)
	}
}
