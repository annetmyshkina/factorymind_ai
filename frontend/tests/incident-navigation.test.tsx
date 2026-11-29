import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import App from "../src/App";
import { createEquipmentApiKey, loadCurrentUser, loadDashboard, loadEquipmentApiKeys, loadIncidentWorkspace, login, revokeEquipmentApiKey, updateIncident, updateTelemetryHealthPolicy } from "../src/api";
import { demoData } from "../src/demo";
import type { CreatedEquipmentApiKey, CurrentUser, DashboardData, EquipmentApiKey, Incident, IncidentWorkspace } from "../src/types";

vi.mock("../src/api", async (importOriginal) => ({
  ...await importOriginal<typeof import("../src/api")>(),
  loadCurrentUser: vi.fn(),
  login: vi.fn(),
  loadDashboard: vi.fn(),
  loadEquipmentApiKeys: vi.fn(),
  createEquipmentApiKey: vi.fn(),
  revokeEquipmentApiKey: vi.fn(),
  loadIncidentWorkspace: vi.fn(),
  updateIncident: vi.fn(),
  updateTelemetryHealthPolicy: vi.fn(),
}));

let data: DashboardData;

const existingApiKey: EquipmentApiKey = {
  id: 7,
  equipment_id: 11,
  name: "Шлюз компрессора",
  key_prefix: "fmk_1234567890abcdef",
  is_active: true,
  created_by_user_id: 1,
  revoked_by_user_id: null,
  created_at: "2026-11-26T10:00:00Z",
  expires_at: null,
  last_used_at: null,
  revoked_at: null,
};

const currentUser: CurrentUser = {
  id: 1,
  username: "test-admin",
  full_name: "Test Administrator",
  role: "admin",
  is_active: true,
  created_at: "2026-01-01T00:00:00Z",
};

beforeEach(() => {
  window.history.replaceState(null, "", "/");
  localStorage.clear();
  sessionStorage.clear();
  sessionStorage.setItem("factorymind-access-token", "test-token");
  vi.clearAllMocks();
  data = structuredClone(demoData);
  vi.mocked(loadCurrentUser).mockResolvedValue(currentUser);
  vi.mocked(login).mockResolvedValue(currentUser);
  vi.mocked(loadDashboard).mockImplementation(async () => ({ data: structuredClone(data), mode: "live" }));
  vi.mocked(loadEquipmentApiKeys).mockResolvedValue([existingApiKey]);
  vi.mocked(updateTelemetryHealthPolicy).mockImplementation(async (equipmentId, payload) => ({
    ...data.telemetryHealth.find((item) => item.equipment_id === equipmentId)!,
    stale_after_seconds: payload.stale_after_seconds,
    status: payload.enabled ? "online" : "not_monitored",
  }));
  vi.mocked(loadIncidentWorkspace).mockImplementation(async (id): Promise<IncidentWorkspace> => ({
    detail: { ...data.incidents.find((item) => item.id === id)!, deviation_ids: [], events: [] },
    deviations: [], analyses: [], resolution: null,
  }));
  vi.mocked(updateIncident).mockImplementation(async (id, payload): Promise<Incident> => {
    const incident = data.incidents.find((item) => item.id === id)!;
    Object.assign(incident, payload);
    return { ...incident };
  });
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

async function openIncidentList() {
  await screen.findByText("Данные в реальном времени");
  fireEvent.click(within(screen.getByRole("navigation", { name: "Основная навигация" })).getByRole("button", { name: /Инциденты/ }));
  fireEvent.click(screen.getByRole("button", { name: "Все" }));
  fireEvent.click(screen.getByRole("button", { name: /Высокая температура нагнетания/ }));
  return screen.findByRole("combobox", { name: "Критичность" });
}

function expectIncidentList() {
  expect(screen.getByRole("heading", { name: "Инциденты", level: 1 })).toBeTruthy();
  expect(screen.getByRole("button", { name: "Все" }).className).toContain("active");
  expect(screen.getByRole("dialog")).toBeTruthy();
}

describe("Навигация при сохранении инцидента", () => {
  it("остаётся в списке и открытой карточке после применения критичности", async () => {
    render(<App />);
    const severity = await openIncidentList();
    fireEvent.change(severity, { target: { value: "high" } });
    fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Применить" }));
    await screen.findByText("Критичность обновлена.");
    expect(updateIncident).toHaveBeenCalledWith(148, { severity: "high" });
    expectIncidentList();
    fireEvent.click(screen.getByRole("button", { name: "Закрыть карточку" }));
    expect(screen.getByRole("heading", { name: "Инциденты", level: 1 })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Все" }).className).toContain("active");
  });

  it("сохраняет список, фильтр и карточку после перезапуска приложения", async () => {
    const app = render(<App />);
    const severity = await openIncidentList();
    fireEvent.change(severity, { target: { value: "high" } });
    fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Применить" }));
    await screen.findByText("Критичность обновлена.");
    app.unmount();
    render(<App />);
    await screen.findByText("Данные в реальном времени");
    await waitFor(expectIncidentList);
    expect((await screen.findByRole("combobox", { name: "Критичность" }) as HTMLSelectElement).value).toBe("high");
  });

  it("оставляет список и карточку на месте при ошибке сохранения", async () => {
    vi.mocked(updateIncident).mockRejectedValueOnce(new Error("Не удалось сохранить"));
    render(<App />);
    const severity = await openIncidentList();
    fireEvent.change(severity, { target: { value: "high" } });
    fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Применить" }));
    await screen.findByText("Не удалось сохранить");
    expectIncidentList();
    expect(screen.queryByText("Критичность обновлена.")).toBeNull();
  });

  it("открывает список и карточку по прямой ссылке без серверного маршрута", async () => {
    window.history.replaceState(null, "", "/ui/#incidents?filter=all&incident=148");
    render(<App />);
    await screen.findByRole("combobox", { name: "Критичность" });
    expectIncidentList();
  });
});

describe("Аутентификация оператора", () => {
  it("показывает вход без сохранённой сессии", async () => {
    sessionStorage.clear();
    render(<App />);

    expect(await screen.findByRole("heading", { name: "Вход в систему" })).toBeTruthy();
    expect(loadDashboard).not.toHaveBeenCalled();
  });

  it("после успешного входа загружает рабочий экран", async () => {
    sessionStorage.clear();
    render(<App />);

    fireEvent.click(await screen.findByRole("button", { name: "Войти" }));

    await screen.findByText("Данные в реальном времени");
    expect(login).toHaveBeenCalledWith("admin", "admin");
    expect(loadDashboard).toHaveBeenCalled();
  });
});

describe("Машинные ключи оборудования", () => {
  it("показывает новый секрет только до закрытия окна", async () => {
    const equipmentId = data.equipment[0].id;
    const created: CreatedEquipmentApiKey = {
      ...existingApiKey,
      id: 8,
      equipment_id: equipmentId,
      name: "Новый HTTP-шлюз",
      key_prefix: "fmk_fedcba0987654321",
      api_key: "fmk_fedcba0987654321_one_time_secret",
    };
    vi.mocked(createEquipmentApiKey).mockResolvedValue(created);
    render(<App />);

    await screen.findByText("Данные в реальном времени");
    fireEvent.click(within(screen.getByRole("navigation", { name: "Основная навигация" })).getByRole("button", { name: /Оборудование/ }));
    fireEvent.click(screen.getAllByRole("button", { name: "Ключи" })[0]);

    const dialog = await screen.findByRole("dialog", { name: "Ключи HTTP-телеметрии" });
    expect(await within(dialog).findByText("Шлюз компрессора")).toBeTruthy();
    fireEvent.change(within(dialog).getByLabelText("Назначение ключа"), { target: { value: "Новый HTTP-шлюз" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "Выпустить ключ" }));

    expect(await within(dialog).findByText(created.api_key)).toBeTruthy();
    expect(createEquipmentApiKey).toHaveBeenCalledWith(equipmentId, {
      name: "Новый HTTP-шлюз",
      expires_at: null,
    });

    fireEvent.click(within(dialog).getByRole("button", { name: "Закрыть управление ключами" }));
    fireEvent.click(screen.getAllByRole("button", { name: "Ключи" })[0]);
    const reopened = await screen.findByRole("dialog", { name: "Ключи HTTP-телеметрии" });
    expect(within(reopened).queryByText(created.api_key)).toBeNull();
  });

  it("отзывает активный ключ после подтверждения", async () => {
    vi.spyOn(window, "confirm").mockReturnValue(true);
    vi.mocked(revokeEquipmentApiKey).mockResolvedValue({
      ...existingApiKey,
      is_active: false,
      revoked_by_user_id: 1,
      revoked_at: "2026-11-27T12:00:00Z",
    });
    render(<App />);

    await screen.findByText("Данные в реальном времени");
    fireEvent.click(within(screen.getByRole("navigation", { name: "Основная навигация" })).getByRole("button", { name: /Оборудование/ }));
    fireEvent.click(screen.getAllByRole("button", { name: "Ключи" })[0]);
    const dialog = await screen.findByRole("dialog", { name: "Ключи HTTP-телеметрии" });
    fireEvent.click(await within(dialog).findByRole("button", { name: "Отозвать" }));

    expect(await within(dialog).findByText("Отозван")).toBeTruthy();
    expect(revokeEquipmentApiKey).toHaveBeenCalledWith(data.equipment[0].id, existingApiKey.id);
  });

  it("не показывает управление ключами пользователю без роли admin", async () => {
    vi.mocked(loadCurrentUser).mockResolvedValue({ ...currentUser, role: "engineer" });
    render(<App />);

    await screen.findByText("Данные в реальном времени");
    fireEvent.click(within(screen.getByRole("navigation", { name: "Основная навигация" })).getByRole("button", { name: /Оборудование/ }));

    expect(screen.queryByRole("button", { name: "Ключи" })).toBeNull();
  });
});

describe("Контроль доставки телеметрии", () => {
  it("позволяет администратору изменить допустимый интервал", async () => {
    render(<App />);

    await screen.findByText("Данные в реальном времени");
    fireEvent.click(within(screen.getByRole("navigation", { name: "Основная навигация" })).getByRole("button", { name: /Оборудование/ }));
    fireEvent.click(screen.getAllByRole("button", { name: "Контроль" })[0]);

    const dialog = await screen.findByRole("dialog", { name: "CMP-01 · телеметрия" });
    fireEvent.change(within(dialog).getByLabelText("Допустимый интервал, секунд"), { target: { value: "120" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "Сохранить" }));

    await waitFor(() => expect(updateTelemetryHealthPolicy).toHaveBeenCalledWith(1, {
      enabled: true,
      stale_after_seconds: 120,
    }));
  });
});
