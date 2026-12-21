# Clinic Appointment Scheduling System

[![Build Status](https://github.com/mishal23/virtual-clinic/actions/workflows/django.yml/badge.svg)](https://github.com/mishal23/virtual-clinic/blob/master/.github/workflows/django.yml)
[![Coverage Status](https://img.shields.io/codecov/c/github/mishal23/virtual-clinic.svg)](https://codecov.io/gh/mishal23/virtual-clinic)
[![CII Best Practices](https://bestpractices.coreinfrastructure.org/projects/1873/badge)](https://bestpractices.coreinfrastructure.org/projects/1873)

A standalone web system for scheduling clinic appointments. Doctors publish their availability as time slots, patients book them online, and staff handle walk-ins. Derived from the Virtual Clinic project with the pharmacy, laboratory and internal-messaging modules removed.

## Introduction

- Steps to setup the project are mentioned [here](./docs/INSTALLATION.md)
- Steps to deploy are mentioned [here](./docs/DEPLOY.md)
- Run the tests with `python manage.py test testing`

## Features

- Common login for all users, patient self-registration

### Admin

- Add/Archive/Restore Doctors, Admins and Patients
- Manage Hospitals/Clinics, Specialities and Symptoms
- Create, edit or remove schedule slots for any doctor, and manage any appointment
- View Activity and System Statistics, CSV import/export, data backup

### Doctor

- Create and delete their own availability slots
- View their appointment list and calendar
- Book walk-in appointments, mark appointments Completed or Cancelled
- View the medical information of patients

### Patient

- Browse available slots and book appointments online
- Reschedule or cancel their own appointments (the slot is released)
- Receive notifications about appointment changes
- Update Medical Information, Profile and Password

## Structure of Repository

- All the documents are in `docs` folder.
- All the UML Diagrams are in `UML Diagrams` folder.
- In the virtualclinic folder
  - `public` folder contains all the templates.
  - `server` folder contains the views (business logic).
  - `testing` folder contains all the tests cases.
  - `virtualclinic` folder contains Django configuration files for the project.

## Contributing

- The repository is open for contributions from all interested developers.
- Also, you can write by opening an Issue and also solve a current issue if possible.
- Fork this project to your Github acoount.
- After forking, clone the repository to local system and make the necessary changes.
- Kindly send Pull Requests with explanation as to what changes you have done.

## Feature Requests

- Incase you would like to see a feature to be implemented in this project, please open an issue, or send an email to me!
- I accept freelancing work to get this project developed and deployed as per your needs. Please send an email on: shahmishal1998@gmail.com to discuss further.

## License

- The software is under MIT License
