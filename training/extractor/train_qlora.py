# %% [markdown]
# # Extractor SLM - QLoRA fine-tune on a free Colab T4 ($0)
#
# Run in Colab: Runtime -> T4 GPU. Upload `data/sft/v1/{train,val}.jsonl` from
# `make sft` (or pull them from your HF dataset repo).
#
# Output: LoRA adapter + Q4_K_M GGUF -> served on CPU by llama.cpp (compose `--profile slm`,
# Container Apps in M4). Then evaluate the GGUF through the *serving* path:
#   resolver-train eval-extractor --data data/raw/drift --backend llm --mlflow
#
# Base model choice: Qwen2.5-1.5B-Instruct. Extraction is a narrow task; 1.5B at Q4 is ~1 GB and
# answers in well under a second on 2-4 vCPUs, which is what keeps Container Apps on CPU.
# If quality falls short in the eval gate, step up to the 3B you used for slm-pii-masker.
#
# Unsloth/TRL APIs move fast; this follows the same API you used in slm-pii-masker. It is NOT run
# in CI (no GPU) - pin the versions that work for you in the first cell.

# %%
# !pip install -q unsloth
# FIRST check you actually got a GPU - "T4 GPU" selected in the menu is not enough; if Colab had
# none free it silently connects a CPU runtime (Unsloth then routes through unsloth_zoo/cpu):
# import torch; assert torch.cuda.is_available(), "No GPU: Runtime > Disconnect and delete runtime"
# from google.colab import files; files.upload()   # train.jsonl, val.jsonl

# %%
import contextlib
import json

BASE_MODEL = "unsloth/Qwen2.5-1.5B-Instruct"
MAX_SEQ = 1024
HP = dict(r=16, lora_alpha=16, epochs=2, lr=2e-4, batch=8, grad_accum=2, seed=3407)

from unsloth import FastLanguageModel  # noqa: E402  (import order matters for Unsloth patches)

model, tokenizer = FastLanguageModel.from_pretrained(
    model_name=BASE_MODEL, max_seq_length=MAX_SEQ, load_in_4bit=True
)
model = FastLanguageModel.get_peft_model(
    model,
    r=HP["r"],
    lora_alpha=HP["lora_alpha"],
    lora_dropout=0,
    bias="none",
    target_modules=["q_proj", "k_proj", "v_proj", "o_proj", "gate_proj", "up_proj", "down_proj"],
    use_gradient_checkpointing="unsloth",
    random_state=HP["seed"],
)

# %%
from datasets import load_dataset  # noqa: E402
from unsloth.chat_templates import get_chat_template, train_on_responses_only  # noqa: E402

tokenizer = get_chat_template(tokenizer, chat_template="qwen-2.5")
ds = load_dataset("json", data_files={"train": "train.jsonl", "validation": "val.jsonl"})


def to_text(batch):
    return {"text": [tokenizer.apply_chat_template(m, tokenize=False) for m in batch["messages"]]}


ds = ds.map(to_text, batched=True, remove_columns=ds["train"].column_names)

# %%
from trl import SFTConfig, SFTTrainer  # noqa: E402

trainer = SFTTrainer(
    model=model,
    tokenizer=tokenizer,  # newer TRL: processing_class=tokenizer
    train_dataset=ds["train"],
    eval_dataset=ds["validation"],
    args=SFTConfig(
        dataset_text_field="text",
        max_seq_length=MAX_SEQ,
        per_device_train_batch_size=HP["batch"],
        gradient_accumulation_steps=HP["grad_accum"],
        num_train_epochs=HP["epochs"],
        learning_rate=HP["lr"],
        lr_scheduler_type="cosine",
        warmup_steps=15,  # transformers 5 removed warmup_ratio
        logging_steps=20,
        eval_strategy="steps",
        eval_steps=100,
        optim="adamw_8bit",
        fp16=True,  # T4 has no bf16
        seed=HP["seed"],
        output_dir="outputs",
        report_to="none",
    ),
)
# loss only on the JSON answer, not on the (long) system prompt
trainer = train_on_responses_only(
    trainer,
    instruction_part="<|im_start|>user\n",
    response_part="<|im_start|>assistant\n",
)
stats = trainer.train()

# %% quick sanity: JSON validity on a few validation rows (full eval happens on the GGUF)
FastLanguageModel.for_inference(model)
val = load_dataset("json", data_files="val.jsonl")["train"].select(range(50))
ok = 0
for row in val:
    prompt = tokenizer.apply_chat_template(row["messages"][:-1], tokenize=False,
                                           add_generation_prompt=True)
    ids = tokenizer(prompt, return_tensors="pt").to("cuda")
    out = model.generate(**ids, max_new_tokens=96, do_sample=False)
    txt = tokenizer.decode(out[0][ids["input_ids"].shape[1]:], skip_special_tokens=True)
    with contextlib.suppress(json.JSONDecodeError):
        ok += json.loads(txt) == json.loads(row["messages"][-1]["content"])
print(f"exact-match on 50 val rows: {ok}/50")

# %% save adapter + GGUF, and the training metadata that M7 registers alongside the model
model.save_pretrained("extractor-lora")
tokenizer.save_pretrained("extractor-lora")
model.save_pretrained_gguf("extractor-gguf", tokenizer, quantization_method="q4_k_m")
with open("extractor-gguf/train_meta.json", "w") as f:
    json.dump(
        {"base_model": BASE_MODEL, "hp": HP, "train_rows": len(ds["train"]),
         "train_loss": stats.training_loss, "val_exact_match_50": ok / 50},
        f, indent=2,
    )
# NOTE: Unsloth writes the quantized file to "extractor-gguf_gguf/<base>.Q4_K_M.gguf" (~940 MB);
# "extractor-gguf/" holds the 16-bit merge (~3 GB) and can be deleted.
# Optional: push to your HF account (free) so Container Apps can pull it in M4:
# model.push_to_hub_gguf("Zain9989/disruption-extractor-gguf", tokenizer,
#                        quantization_method="q4_k_m", token="hf_...")
