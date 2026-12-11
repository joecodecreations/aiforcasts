"""Deterministic AI-relevance check on title + description (+ URL slug and domain).

check() returns "yes", "maybe" or "no":
  yes   -> keep
  maybe -> only a weak hint in the title and no description yet: enrich, then call again
  no    -> drop

Rules (distinct terms are counted, not occurrences):
  * blocked domain -> no;  AI-only domain (config/domains.yaml ai_domains) -> yes
  * any STRONG term in the title -> yes
  * 2+ WEAK terms in the title -> yes
  * 1 WEAK title term + (STRONG in description or an AI word in the URL slug) -> yes
  * no title hit: 2+ STRONG terms in the description, or 1 STRONG + URL slug hit -> yes
  * 1 WEAK title term or a URL-slug hit and no description to look at -> maybe

"AI" is matched case-sensitively as a whole word, so "Al" names, "Maine", "rain", "Ai Weiwei"
and words containing "ai" never count. "agent" alone is weak; "AI agent" is strong via "AI".
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from . import domains

# (name, pattern, flags, negative-context pattern or None)
_STRONG = [
    # Case-sensitive acronyms / product names
    ("AI", r"\bA\.I\.|\bAIs?\b|\bGenAI\b", 0, None),
    ("xAI", r"\bxAI\b", 0, None),
    ("LLM", r"\bLLMs?\b|\bVLMs?\b|\bSLMs?\b|\bVLAs?\b", 0, None),
    ("AGI", r"\bAGI\b|\bASI\b(?= )", 0, r"\bArm\b|\bASIC"),
    ("RLHF", r"\bRLHF\b|\bRLVR\b", 0, None),
    ("MCP", r"\bMCP\b", 0, r"\bMinecraft\b|Microsoft Certified|\bMaster Control\b"),
    ("GPT", r"\bGPTs?\b|\bGPT-?\d", 0, r"\b(partition|GUID|UEFI|MBR|disk|disks|boot|bootloader)\b"),
    ("Gemini", r"\bGemini\b", 0,
     r"gemini://|\b[Pp]rotocol\b|\bcapsule|\bNASA\b|\bApollo\b|\bspacecraft\b|\bastronaut|\bzodiac\b|\b[Tt]wins\b|Gemini Space Station|Winklevoss"),
    ("Claude", r"\bClaude\b", 0,
     r"\b(Monet|Debussy|Shannon|L[ée]vi-Strauss|Van Damme|Chabrol|Lanzmann|Bernard|Lorrain|Rains|Cahun|Perrault)\b"),
    ("Llama", r"\bLlama\b|\bLlama[- ]?\d|llama\.cpp", 0, r"\b(alpaca|animal|farm|wool|zoo|ranch)s?\b"),
    ("Mistral", r"\bMistral\b", 0, r"\bwind\b"),
    ("Grok", r"\bGrok\b|\bGrokipedia\b", 0, None),
    ("Sora", r"\bSora\b", 0, None),
    ("Veo", r"\bVeo ?\d", 0, None),
    ("Qwen", r"\bQwen", 0, None),
    ("Kimi", r"\bKimi[- ]K\d|\bKimi\b", 0, None),
    ("Gemma", r"\bGemma ?\d|\bGemma\b", 0, r"\bArterton\b|\bChan\b|\bCollins\b"),
    ("Phi", r"\bPhi-\d", 0, None),
    ("TPU", r"\bTPUs?\b", 0, None),
    ("DCGPU", r"\b(?:H100|H200|B200|B300|GB200|GB300|MI300X?|MI325X|MI350|MI355X)s?\b", 0, None),
    ("Codex", r"\bCodex\b", 0,
     r"\b(manuscript|medieval|Sinaiticus|Seraphinianus|Leicester|Gigas|Alimentarius|Vaticanus|Mendoza|Borgia|Astartes)\b"),
    ("Copilot", r"\bCopilot\b", 0, r"\b(airline|aircraft|cockpit|flight|plane|pilot)s?\b"),
    ("Perplexity", r"\bPerplexity\b", 0, None),
    ("Groq", r"\bGroq\b", 0, None),
    ("model names", r"\bOLMo\b|\bAi2\b|\bAI2\b|\bNemotron\b|\b(?:Magi|Dev|Code)stral\b|\bGLM-?\d|\bMiniMax\b|"
                    r"\bHunyuan\b|\bSeed(?:ance|ream)\b|\bNano Banana\b|\bImagen ?\d|\bStable Audio\b|\bGPT-?OSS\b", 0, None),
    # Case-insensitive phrases
    ("artificial intelligence", r"\bartificial[- ]intelligence\b", re.I, None),
    ("machine learning", r"\bmachine[- ]learning\b|\bdeep[- ]learning\b", re.I, None),
    ("neural network", r"\bneural[- ]net(?:work)?s?\b|\bneural (?:model|network)s?\b", re.I, None),
    ("language model", r"\blanguage[- ]models?\b|\bfoundation[- ]models?\b|\bfrontier (?:model|lab|AI)s?\b|"
                       r"\breasoning models?\b|\bworld models?\b|\bmodel weights\b|\bopen[- ]weights?\b", re.I, None),
    ("generative", r"\bgenerative (?:AI|model|video|image|music|audio|search)s?\b|\bgen ?AI\b", re.I, None),
    ("diffusion", r"\bdiffusion models?\b|\bstable diffusion\b|\btext[- ]to[- ](?:image|video|speech|music|3d)\b", re.I, None),
    ("chatbot", r"\bchat ?bots?\b|\bchatgpt\b", re.I, None),
    ("openai", r"\bopenai\b", re.I, None),
    ("anthropic", r"\banthropic\b", re.I, r"\banthropic principle\b"),
    ("deepmind", r"\bdeep ?mind\b", re.I, None),
    ("deepseek", r"\bdeepseek\b", re.I, None),
    ("hugging face", r"\bhugging ?face\b", re.I, None),
    ("local llm tools", r"\bollama\b|\bllama\.cpp\b|\bvllm\b|\bsglang\b|\bmlx-lm\b|\bgguf\b|\blm studio\b", re.I, None),
    ("ml frameworks", r"\bpytorch\b|\btensorflow\b|\bkeras\b|\bjax\b(?= )", re.I, r"\bJAX-RS\b"),
    ("midjourney", r"\bmidjourney\b|\belevenlabs\b|\brunway ?ml\b|\bstability ai\b|\bcharacter\.ai\b", re.I, None),
    ("alpha-models", r"\balpha(?:fold|go|zero|proof|evolve|geometry|star|dev|code|genome|earth)\b", re.I, None),
    ("coding agents", r"\bclaude code\b|\bgemini cli\b|\bcodex cli\b|\bcoding (?:agent|assistant)s?\b|\bvibe[- ]?cod(?:e|ed|ing|er|ers)\b|"
                      r"\bnotebooklm\b|\bagentic\b|\bagent skills\b|\bai-?powered\b", re.I, None),
    ("prompt injection", r"\bprompt[- ]injections?\b|\bjailbreak(?:s|ing)? (?:an? )?(?:LLM|AI|model|chatbot)s?\b", re.I, None),
    ("superintelligence", r"\bsuperintelligen(?:ce|t)\b|\bintelligence explosion\b|\brecursive self[- ]improvement\b|\bAI 2027\b", re.I, None),
    ("ai people", r"\b(?:sam altman|altman|dario amodei|amodei|demis hassabis|hassabis|karpathy|sutskever|"
                  r"yann lecun|lecun|geoffrey hinton|mustafa suleyman|mira murati|yoshua bengio)\b", re.I, None),
    ("deepfake", r"\bdeep ?fakes?\b|\bvoice clon(?:e|es|ing)\b|\bnudify\b|\bundress(?:ing)? apps?\b", re.I, None),
    ("ml terms", r"\bcomputer vision\b|\breinforcement learning\b|\bmixture[- ]of[- ]experts\b|\bchain[- ]of[- ]thought\b|"
                 r"\bhallucinat(?:e|es|ed|ion|ions|ing)\b|\bmultimodal\b|\bsynthetic data\b|\btransformer models?\b|"
                 r"\bbackpropagation\b|\bembedding models?\b|\bsparse autoencoders?\b|\binterpretability\b", re.I, None),
    ("benchmarks", r"\bswe-?bench\b|\barc-?agi\b|\bmmlu\b|\bimagenet\b|\bhumanity'?s last exam\b|\bfrontiermath\b|\blmarena\b|\bchatbot arena\b", re.I, None),
    ("apple intelligence", r"\bapple intelligence\b|\balexa\+|\bmeta ai\b|\bgoogle ai\b|\bmicrosoft ai\b|\bbing chat\b", re.I, None),
]

_WEAK = [
    ("agent", r"\bagents?\b", re.I, r"\b(?:secret|FBI|CIA|real estate|travel|border|federal|ICE|free) agents?\b|\buser[- ]agents?\b"),
    ("model", r"\bmodels?\b(?= (?:release|launch|weights|card)s?\b)", re.I, None),
    ("neural", r"\bneural\b", re.I, r"\bneuralink\b"),
    ("ML", r"\bML\b", 0, r"\bStandard ML\b|\bOCaml\b|\bSML\b|\bmilliliters?\b"),
    ("NLP", r"\bNLP\b", 0, None),
    ("RAG", r"\bRAG\b", 0, None),
    ("gpu", r"\bGPUs?\b|\bCUDA\b|\bNPUs?\b|\baccelerators?\b", re.I, None),
    ("nvidia", r"\bnvidia\b|\bjensen huang\b", re.I, None),
    ("chips", r"\b(?:ai )?chips?\b|\bsemiconductors?\b|\bdata ?cent(?:er|re)s?\b|\bgigawatts?\b|\bstargate\b|\bcerebras\b|\bcoreweave\b", re.I, r"\bpotato chips?\b|\bchocolate chips?\b"),
    ("inference", r"\binference\b|\btransformers?\b|\b(?:en|de)coders?\b|\bcomputer[- ]use\b|\bparameters\b|(?<![$€£\d.])\b\d{1,4}(?:\.\d+)?B\b(?! ?(?:valuation|deal|round|funding|revenue|dollars|users))|\bfine[- ]?tun(?:e|ed|es|ing)\b|\btoken(?:s|izer|ization)\b|\bembeddings?\b|\bdistillation\b|\btraining runs?\b|\bbenchmarks?\b", re.I, r"\bauth(?:entication)? tokens?\b|\bAPI tokens?\b|\bcrypto\b|\bJWT\b"),
    ("robots", r"\brobots?\b|\brobotics\b|\bhumanoids?\b|\bself-driving\b|\brobotaxis?\b|\bwaymo\b|\bautonomous (?:car|vehicle|driving|truck)s?\b|\bfull self-driving\b|\boptimus\b", re.I, None),
    ("assistants", r"\bsiri\b|\balexa\b|\bbard\b|\bcursor\b|\bwindsurf\b|\bcognition\b|\bdevin\b|\bmanus\b|\blovable\b|\breplit\b", re.I, r"\bmouse cursor\b|\bcursor position\b|\btext cursor\b"),
    ("algorithmic", r"\bautomation\b|\bautomated\b|\balgorithms?\b|\bspeech recognition\b|\bOCR\b|\bbots?\b|\bjailbreak(?:s|ing)?\b|\bsynthetic\b", re.I, None),
    ("intelligence", r"\bintelligence\b|\bsentien(?:t|ce)\b|\bconscious(?:ness)?\b", re.I, r"\b(?:threat|business|signals|military|central) intelligence\b|\bintelligence agenc"),
]

_URL_HINT = re.compile(
    r"\b(?:ai|genai|llms?|gpt[ -]?\d\w*|chatgpt|openai|anthropic|claude|gemini|deepmind|deepseek|qwen|llama|mistral|"
    r"grok|agentic|copilot|artificial intelligence|machine learning|language models?|neural networks?|chatbots?|"
    r"deepfakes?|prompt injection)\b")


def _compile(spec):
    out = []
    for name, pat, flags, neg in spec:
        out.append((name, re.compile(pat, flags), re.compile(neg, re.I if flags else 0) if neg else None))
    return out


STRONG = _compile(_STRONG)
WEAK = _compile(_WEAK)


def _norm(text: str) -> str:
    return (text or "").replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')


def _hits(terms, text: str) -> set[str]:
    found = set()
    if not text:
        return found
    for name, rx, neg in terms:
        if rx.search(text) and not (neg and neg.search(text)):
            found.add(name)
    return found


def url_slug_text(url: str) -> str:
    _, path = domains.host_path(url)
    return re.sub(r"[^a-z0-9]+", " ", path).strip()


@dataclass
class Verdict:
    result: str                      # yes | maybe | no
    reason: str
    title_strong: set = field(default_factory=set)
    title_weak: set = field(default_factory=set)
    desc_strong: set = field(default_factory=set)
    url_hit: bool = False


def check(title: str, description: str = "", url: str = "") -> Verdict:
    title, description = _norm(title), _norm(description)
    if url and domains.is_blocked(url):
        return Verdict("no", "blocked domain")
    ts, tw = _hits(STRONG, title), _hits(WEAK, title)
    ds = _hits(STRONG, description) if description else set()
    uh = bool(url and _URL_HINT.search(url_slug_text(url)))
    v = Verdict("no", "no AI terms", ts, tw, ds, uh)
    if url and domains.is_ai_domain(url):
        v.result, v.reason = "yes", "AI domain"
    elif ts:
        v.result, v.reason = "yes", "title: " + ",".join(sorted(ts))
    elif len(tw) >= 2:
        v.result, v.reason = "yes", "title weak x2: " + ",".join(sorted(tw))
    elif tw and (ds or uh):
        v.result, v.reason = "yes", "title weak + " + ("desc: " + ",".join(sorted(ds)) if ds else "url")
    elif len(ds) >= 2 or (ds and uh):
        v.result, v.reason = "yes", "desc: " + ",".join(sorted(ds)) + (" + url" if uh else "")
    elif (tw or uh) and not description:
        v.result, v.reason = "maybe", "weak hint, needs description"
    return v


def is_relevant(title: str, description: str = "", url: str = "") -> bool:
    return check(title, description, url).result == "yes"
