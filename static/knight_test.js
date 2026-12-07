const form = document.getElementById("knight-test-form");
const button = document.getElementById("start-knight-test");
const clearance = document.getElementById("knight-clearance");
const outcome = document.getElementById("knight-test-status");
const cells = [...document.querySelectorAll(".knight-test-square")];
const simulation = document.body.dataset.simulation === "true";
let submitting = false;
let generation = 0;
let result = { phase: "idle" };
let error = "";

function render() {
    button.disabled = submitting || result.phase === "running";
    clearance.disabled = button.disabled;
    outcome.textContent = error || result.message || "Готово к проверке расстановки.";
    outcome.classList.toggle("knight-test-error", Boolean(error) || ["mismatch", "error"].includes(result.phase));
}

async function poll() {
    const sequence = generation;
    try {
        const [testResponse, statusResponse] = await Promise.all([
            fetch("/api/test/knight", { cache: "no-store" }),
            fetch("/api/status", { cache: "no-store" }),
        ]);
        if (!testResponse.ok || !statusResponse.ok) throw new Error();
        const [next, status] = await Promise.all([testResponse.json(), statusResponse.json()]);
        if (generation === sequence && !submitting) {
            result = next;
            const detected = new Set(status.active_squares);
            for (const cell of cells) {
                const marker = cell.dataset.marker;
                const simulated = marker === "blocker" || marker === (result.phase === "done" ? "target" : "source");
                cell.classList.toggle("detected", simulation ? simulated : detected.has(cell.dataset.square));
            }
            render();
        }
    } catch {
        if (!submitting) outcome.textContent = "Нет связи с сервером. Повторяем подключение.";
    } finally {
        window.setTimeout(poll, 500);
    }
}

form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (button.disabled) return;
    const margin = clearance.valueAsNumber;
    submitting = true;
    generation += 1;
    error = "";
    render();
    try {
        const response = await fetch("/api/test/knight", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ clearance_mm: margin }),
        });
        const next = await response.json();
        if (!response.ok) throw new Error(next.message);
        result = next;
    } catch (err) {
        error = err.message || "Не удалось запустить проверку.";
    } finally {
        submitting = false;
        render();
    }
});

poll();
