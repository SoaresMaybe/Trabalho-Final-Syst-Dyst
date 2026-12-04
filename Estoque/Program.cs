using Estoque;
using MySqlConnector;
using RabbitMQ.Client;
using StackExchange.Redis;

static string Config(string nome, string padrao) => Environment.GetEnvironmentVariable(nome) ?? padrao;
static string Endereco(string variavel, string variavelArquivo, string padrao)
{
    if (Environment.GetEnvironmentVariable(variavel) is { Length: > 0 } endereco) return endereco;
    return Environment.GetEnvironmentVariable(variavelArquivo) is { Length: > 0 } arquivo
        ? File.ReadAllText(arquivo).Trim() : padrao;
}

if (args is ["healthcheck"])
{
    using var http = new HttpClient { Timeout = TimeSpan.FromSeconds(3) };
    try
    {
        using var resposta = await http.GetAsync("http://127.0.0.1:8083/health");
        Environment.ExitCode = resposta.IsSuccessStatusCode ? 0 : 1;
    }
    catch (Exception e) when (e is HttpRequestException or OperationCanceledException)
    {
        Console.Error.WriteLine(e.Message);
        Environment.ExitCode = 1;
    }
    return;
}

await using var app = WebApplication.CreateSlimBuilder().Build();
Saude? saude = null;
app.MapGet("/health", async (CancellationToken ct) =>
{
    var sonda = Volatile.Read(ref saude);
    using var prazo = CancellationTokenSource.CreateLinkedTokenSource(ct);
    prazo.CancelAfter(TimeSpan.FromSeconds(2));
    try
    {
        if (sonda != null && await sonda.VerificarAsync(prazo.Token))
            return Results.Ok(new { status = "UP" });
    }
    catch (Exception e) when (e is MySqlException or RedisException or ObjectDisposedException or OperationCanceledException) { }
    return Results.Json(new { status = "DOWN" }, statusCode: 503);
});
app.Urls.Add("http://0.0.0.0:8083");
await app.StartAsync();
var fim = app.Lifetime.ApplicationStopping;

var banco = new MySqlConnectionStringBuilder
{
    Database = "loja",
    UserID = Config("MYSQL_USER", "estoque"),
    Password = Config("MYSQL_PASSWORD", "estoque_dev")
};
var broker = new ConnectionFactory
{
    HostName = Config("RABBITMQ_HOST", "localhost"),
    Port = int.Parse(Config("RABBITMQ_PORT", "5672")),
    UserName = Config("RABBITMQ_USER", "pedidos"),
    Password = Config("RABBITMQ_PASSWORD", "pedidos_dev"),
    AutomaticRecoveryEnabled = false
};

try
{
    while (!fim.IsCancellationRequested)
    {
        try
        {
            var mysql = new Uri("mysql://" + Endereco("MYSQL_ENDPOINT", "MYSQL_ENDPOINT_FILE", Config("MYSQL_HOST", "localhost") + ":3306"));
            banco.Server = mysql.Host;
            banco.Port = (uint)mysql.Port;
            var connectionString = banco.ConnectionString;
            var reservas = new ReservasMySql(connectionString);
            var enderecoRedis = Endereco("REDIS_ADDR", "REDIS_ADDR_FILE", "localhost:6379");
            using var redis = await ConnectionMultiplexer.ConnectAsync(enderecoRedis);
            var cache = new CacheSaldos(redis.GetDatabase(), reservas);
            await cache.AtualizarAsync(fim);
            await Consumidor.ExecutarAsync(broker, reservas, cache, consumindo =>
                Volatile.Write(ref saude, new Saude(connectionString, redis, consumindo)), fim);
        }
        catch (Exception e) when (!fim.IsCancellationRequested)
        {
            Volatile.Write(ref saude, null);
            Console.Error.WriteLine($"Consumo interrompido: {e.Message}. Nova tentativa em 3 segundos.");
            await Task.Delay(TimeSpan.FromSeconds(3), fim);
        }
    }
}
catch (OperationCanceledException) when (fim.IsCancellationRequested) { }
finally { await app.StopAsync(); }
