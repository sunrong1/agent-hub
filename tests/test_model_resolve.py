from hub.adapters.hermes import read_default_model

def test_reads_model_default(tmp_path):
    p = tmp_path / "config.yaml"
    p.write_text("model:\n  default: MiniMax-M3.1-Flash\n  provider: minimax-cn\n")
    assert read_default_model(str(p)) == "MiniMax-M3.1-Flash"
