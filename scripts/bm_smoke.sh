set -a; source ~/bin/inv.env.dev; 
set +a  
uv run python -m tests.benchmark.cli run --estate /Users/rthumm200/workspace/repos/example-commerce --questions operator/cvg-1/questions.v1.json --corpus operator/cvg-1/corpus.json --out operator/benchmarks --only A01 --runs 1
