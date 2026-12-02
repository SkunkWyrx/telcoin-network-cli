using System.Net;
using System.Text;

static class RpcMonitorTests {
    sealed class Fake(Queue<string> answers) : HttpMessageHandler {
        public readonly List<HttpRequestMessage> Requests=[];
        protected override async Task<HttpResponseMessage> SendAsync(HttpRequestMessage request,CancellationToken cancel) {
            Requests.Add(request);
            if(request.RequestUri!.Host.EndsWith("monitoring.azure.com")) {
                if(request.Content!.Headers.ContentLength is not > 0)
                    throw new Exception("Azure metrics requires a known Content-Length before sending");
                var body=await request.Content!.ReadAsStringAsync(cancel);
                if(!body.Contains("Oprail.AdiriRPC"))throw new Exception("Metric namespace changed");
                return new(HttpStatusCode.OK);
            }
            var value=answers.Dequeue();
            if(value=="fail") throw new HttpRequestException("fixture failure");
            return new(HttpStatusCode.OK) { Content=new StringContent("{\"result\":\""+value+"\"}",Encoding.UTF8,"application/json") };
        }
    }
    sealed class NativeFake(string body) : HttpMessageHandler {
        protected override Task<HttpResponseMessage> SendAsync(HttpRequestMessage request,CancellationToken cancel) {
            if(request.RequestUri!.Port!=9090 || request.RequestUri.AbsolutePath!="/status")throw new Exception("Expected private native status only");
            return Task.FromResult(new HttpResponseMessage(HttpStatusCode.OK){Content=new StringContent(body,Encoding.UTF8,"application/json")});
        }
    }
    public static async Task Run() {
        var status=System.Text.Json.Nodes.JsonNode.Parse("""{"source":"native-consensus","chain_id":2017,"sample_stale":false,"rpc_healthy":true,"ready":true,"metrics_valid":true,"gossip_fresh":true,"network_ready":true,"observer":1,"tip":100,"executed":100,"distance":0}""")!;
        status["genesis_hash"]=NativeConsensus.Genesis(2017);
        var valid=await NativeConsensus.Read(new HttpClient(new NativeFake(status.ToJsonString())),"10.52.0.4",2017);
        if(!NativeConsensus.Ready(valid))throw new Exception("Healthy native status rejected");
        status["ready"]=false;
        if(NativeConsensus.Ready(status))throw new Exception("Degraded serving is not strict readiness");
        foreach(var field in new[]{"sample_stale","rpc_healthy","chain_id","genesis_hash"}) {
            var bad=status.DeepClone();
            bad[field]=field switch { "sample_stale" => System.Text.Json.Nodes.JsonValue.Create(true), "rpc_healthy" => System.Text.Json.Nodes.JsonValue.Create(false), "chain_id" => System.Text.Json.Nodes.JsonValue.Create(731), _ => System.Text.Json.Nodes.JsonValue.Create("wrong") };
            var rejected=false;
            try { await NativeConsensus.Read(new HttpClient(new NativeFake(bad.ToJsonString())),"10.52.0.4",2017); }
            catch(InvalidOperationException) { rejected=true; }
            if(!rejected)throw new Exception("Invalid native status accepted: "+field);
        }

        var transport=new Fake(new(["0x7e1","0x64","fail","0x7e1","0x64"]));
        var native=new Queue<bool?>([true,null]);
        var monitor=new RpcMonitor(new HttpClient(transport),()=>Task.FromResult("fixture-token"),"https://public.example",_=>Task.FromResult(native.Dequeue()),2017,"/fixture-resource","centralus");
        var sample=await monitor.Sample(default);
        if(!sample["LagIncident"] || sample["OutageIncident"])throw new Exception("Native consensus unhealthy signal");
        for(var i=0;i<3;i++)if(monitor.Advance(sample)["LagIncident"]!=(i==2?1:0))throw new Exception("Three-sample debounce");
        if(monitor.Advance(new(){["LagIncident"]=false})["LagIncident"]!=0)throw new Exception("Recovery reset");
        sample=await monitor.Sample(default);
        if(!sample["OutageIncident"] || sample.ContainsKey("LagIncident"))throw new Exception("Outage handling");
        sample=await monitor.Sample(default);
        if(sample["OutageIncident"] || sample.ContainsKey("LagIncident"))throw new Exception("Unknown native health cannot publish recovery");
        var at=DateTimeOffset.UtcNow.AddMinutes(1);
        monitor.Advance(new(){["LagIncident"]=true},at);
        monitor.Advance(new(){["LagIncident"]=true},at.AddMinutes(1));
        if(monitor.Advance(new(){["LagIncident"]=true},at.AddMinutes(4))["LagIncident"]!=0)throw new Exception("Stale streak resets after sampling gap");
        var wrong=new RpcMonitor(new HttpClient(new Fake(new(["0x2db"]))),()=>Task.FromResult("fixture"),"https://public.example",_=>Task.FromResult<bool?>(false),2017,"/fixture","centralus");
        if(!(await wrong.Sample(default))["OutageIncident"])throw new Exception("Wrong network cannot report healthy");
        var publish=new Fake(new(["0x7e1","0x64"]));
        var publisher=new RpcMonitor(new HttpClient(publish),()=>Task.FromResult("fixture-token"),"https://public.example",_=>Task.FromResult<bool?>(false),2017,"/fixture-resource","centralus");
        await publisher.Tick(default);
        var writes=publish.Requests.Where(r=>r.RequestUri!.Host=="centralus.monitoring.azure.com").ToArray();
        if(writes.Length!=2 || writes.Any(r=>r.Headers.Authorization?.Parameter!="fixture-token"))throw new Exception("Authenticated independent metrics publication");
        Console.WriteLine("RPC monitor debounce, outage/native isolation and independent publication checks passed.");
    }
}
