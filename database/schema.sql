-- AI SQL Assistant sample database (MySQL 8.x)
-- Run as an administrative user (e.g. root). Safe to re-run: it drops and recreates company_db.

DROP DATABASE IF EXISTS company_db;
CREATE DATABASE company_db CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
USE company_db;

CREATE TABLE departments (
    department_id   INT AUTO_INCREMENT PRIMARY KEY,
    department_name VARCHAR(100) NOT NULL,
    location        VARCHAR(100) NOT NULL,
    annual_budget   DECIMAL(12,2) NOT NULL,
    CONSTRAINT uq_departments_name UNIQUE (department_name)
) ENGINE=InnoDB;

CREATE TABLE employees (
    employee_id    INT AUTO_INCREMENT PRIMARY KEY,
    employee_name  VARCHAR(100) NOT NULL,
    email          VARCHAR(150) NOT NULL,
    job_title      VARCHAR(100) NOT NULL,
    salary         DECIMAL(10,2) NOT NULL,
    hire_date      DATE NOT NULL,
    department_id  INT NOT NULL,
    manager_id     INT NULL,
    CONSTRAINT uq_employees_email UNIQUE (email),
    CONSTRAINT fk_employees_department FOREIGN KEY (department_id) REFERENCES departments(department_id),
    CONSTRAINT fk_employees_manager FOREIGN KEY (manager_id) REFERENCES employees(employee_id),
    INDEX idx_employees_department (department_id),
    INDEX idx_employees_salary (salary),
    INDEX idx_employees_hire_date (hire_date)
) ENGINE=InnoDB;

CREATE TABLE projects (
    project_id     INT AUTO_INCREMENT PRIMARY KEY,
    project_name   VARCHAR(150) NOT NULL,
    department_id  INT NOT NULL,
    start_date     DATE NOT NULL,
    end_date       DATE NULL,
    budget         DECIMAL(12,2) NOT NULL,
    status         VARCHAR(20) NOT NULL,
    CONSTRAINT fk_projects_department FOREIGN KEY (department_id) REFERENCES departments(department_id),
    INDEX idx_projects_department (department_id),
    INDEX idx_projects_status (status)
) ENGINE=InnoDB;

CREATE TABLE employee_projects (
    employee_id      INT NOT NULL,
    project_id       INT NOT NULL,
    role_on_project  VARCHAR(80) NOT NULL,
    hours_allocated  INT NOT NULL,
    assigned_date    DATE NOT NULL,
    PRIMARY KEY (employee_id, project_id),
    CONSTRAINT fk_ep_employee FOREIGN KEY (employee_id) REFERENCES employees(employee_id),
    CONSTRAINT fk_ep_project FOREIGN KEY (project_id) REFERENCES projects(project_id),
    INDEX idx_ep_project (project_id)
) ENGINE=InnoDB;

CREATE TABLE salaries (
    salary_id       INT AUTO_INCREMENT PRIMARY KEY,
    employee_id     INT NOT NULL,
    salary_amount   DECIMAL(10,2) NOT NULL,
    effective_from  DATE NOT NULL,
    effective_to    DATE NULL,
    change_reason   VARCHAR(100) NOT NULL,
    CONSTRAINT fk_salaries_employee FOREIGN KEY (employee_id) REFERENCES employees(employee_id),
    INDEX idx_salaries_employee_date (employee_id, effective_from)
) ENGINE=InnoDB;
