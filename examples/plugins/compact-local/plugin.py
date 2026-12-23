"""Keep manual summaries, use the host's offline digest for automatic compaction."""


def register(ctx):
    standard = ctx.require("standard")

    @ctx.provide("compression", label="本地摘要")
    def compress(request):
        if request["mode"] == "manual":
            return standard(request)
        return {"mode": "digest"}
