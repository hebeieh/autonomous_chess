const simulation = document.body.dataset.simulation === "true";
const squares = [...document.querySelectorAll(".square")];
const startForm = document.getElementById("start-form");
const actions = document.getElementById("turn-actions");
const message = document.getElementById("game-message");
const error = document.getElementById("game-error");
const confirmMove = document.getElementById("confirm");
const endGame = document.getElementById("end");
const promotion = document.getElementById("promotion");
const promotionLabel = document.getElementById("promotion-label");
const history = document.getElementById("move-history");
const emptyHistory = document.getElementById("empty-history");
const symbols = { k: "♚", q: "♛", r: "♜", b: "♝", n: "♞", p: "♟" };
const names = { k: "король", q: "ферзь", r: "ладья", b: "слон", n: "конь", p: "пешка" };
const initial = {};
for (const [rank, pieces] of [[1, "RNBQKBNR"], [2, "PPPPPPPP"], [7, "pppppppp"], [8, "rnbqkbnr"]]) {
    [...pieces].forEach((piece, index) => { initial["abcdefgh"[index] + rank] = piece; });
}

let game = { phase: "idle" };
let selected = null;
let pendingPromotion = null;
let submitting = false;
let generation = 0;

function render() {
    const { phase, pieces = initial, history: moves = [] } = game;
    const idle = phase === "idle";
    const active = !["idle", "over", "fault"].includes(phase);
    const canSelect = simulation && phase === "player";
    const promoting = phase === "player_promotion" || Boolean(pendingPromotion);
    const canConfirm = phase === "setup" || phase === "player_promotion" || pendingPromotion ||
        (!simulation && ["player", "player_capture", "bot_capture", "bot_ready", "bot_verify", "bot_promotion"].includes(phase));
    startForm.hidden = active;
    actions.hidden = idle;
    confirmMove.hidden = !canConfirm;
    promotion.hidden = !promoting;
    promotionLabel.hidden = !promoting;
    endGame.disabled = submitting || phase === "busy";
    confirmMove.disabled = submitting || phase === "busy";
    startForm.querySelector("button").disabled = submitting;
    message.textContent = game.message || (simulation ? "Выберите уровень бота." :
        "Расставьте фигуры в начальной позиции и выберите уровень бота.");
    confirmMove.textContent = phase === "setup" ? "Проверить расстановку" : "Подтвердить";

    for (const button of squares) {
        const square = button.dataset.square;
        const piece = pieces[square];
        const token = button.querySelector(".piece");
        const type = piece?.toLowerCase();
        const white = piece && piece !== type;
        token.textContent = type ? symbols[type] : "";
        token.className = "piece" + (piece ? (white ? " white" : " black") : "");
        button.classList.toggle("selected", square === selected);
        button.dataset.playable = canSelect;
        button.tabIndex = canSelect ? 0 : -1;
        button.setAttribute("aria-label", piece ? `${square}, ${white ? "белые" : "чёрные"}, ${names[type]}` : square);
    }

    const lastRenderedHistory = history.dataset.moves;
    const moveText = moves.join(" ");
    if (lastRenderedHistory !== moveText) {
        history.replaceChildren();
        for (let i = 0; i < moves.length; i += 2) {
            const item = document.createElement("li");
            item.textContent = moves.slice(i, i + 2).join("  ");
            history.append(item);
        }
        history.dataset.moves = moveText;
        history.scrollTop = history.scrollHeight;
    }
    emptyHistory.hidden = moves.length > 0;
}

function apply(next) {
    if (next.phase !== game.phase || next.revision !== game.revision) {
        selected = null;
        pendingPromotion = null;
    }
    game = next;
    render();
}

async function post(action, data = {}) {
    if (submitting) return;
    submitting = true;
    generation += 1;
    error.hidden = true;
    render();
    try {
        const result = await fetch(`/api/game/${action}`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(data),
        });
        const next = await result.json();
        if (!result.ok) throw new Error(next.message);
        apply(next);
    } catch (err) {
        error.textContent = err.message;
        error.hidden = false;
    } finally {
        submitting = false;
        render();
    }
}

function advance(data = {}) {
    return post("advance", { revision: game.revision, ...data });
}

startForm.addEventListener("submit", (event) => {
    event.preventDefault();
    post("start", { difficulty: document.getElementById("difficulty").value });
});

confirmMove.addEventListener("click", () => {
    if (pendingPromotion) {
        advance({ move: pendingPromotion + promotion.value });
    } else if (game.phase === "player_promotion") {
        advance({ promotion: promotion.value });
    } else {
        advance();
    }
});

endGame.addEventListener("click", () => post("end"));

for (const button of squares) {
    button.addEventListener("click", () => {
        if (!simulation || game.phase !== "player" || submitting) return;
        const square = button.dataset.square;
        const piece = game.pieces[square];
        pendingPromotion = null;
        if (piece && piece === piece.toUpperCase()) {
            selected = square === selected ? null : square;
        } else if (selected) {
            const move = selected + square;
            if (game.pieces[selected] === "P" && square.endsWith("8")) {
                pendingPromotion = move;
            } else {
                selected = null;
                advance({ move });
            }
        }
        render();
    });
}

async function poll() {
    const sequence = generation;
    try {
        const response = await fetch("/api/game", { cache: "no-store" });
        if (response.ok) {
            const next = await response.json();
            if (generation === sequence && !submitting) apply(next);
        }
    } catch {
        if (!submitting) {
            error.textContent = "Нет связи с сервером. Повторяем подключение.";
            error.hidden = false;
        }
    } finally {
        window.setTimeout(poll, 600);
    }
}

render();
poll();
